# Proposal: Complete Nautilus Full Integration

## Intent

The NautilusTrader migration is architecturally complete (kernel, actors, strategy, events) but `nautilus_trade_fill` is not yet the default execution mode. The legacy `TradeSimulator` path remains canonical, which means the project cannot claim Nautilus as the real backtest/paper/live engine. This program promotes Nautilus-native fills to default, closes parity gaps, and unblocks the full strategy promotion ladder from backtest through testnet.

**Business problem:** Ramiro cannot trust native-mode results as canonical while compat mode is the default. The hunt-for-edge workflow (Generator mass batch) still routes through legacy cache. The promotion ladder from backtest → paper → testnet has manual gaps.

## Scope

### Program Structure

This is a **multi-slice program**, not a monolithic change. Four sequential slices:

| Slice | Name | Purpose | Est. Lines |
|-------|------|---------|------------|
| **B1** | `promote-nautilus-native-default` | Make `nautilus_trade_fill` the CLI/UI default, remove experimental metadata, add parity CI gate | ~250-350 |
| B2 | `nautilus-automated-parity-gates` | Automate compat-vs-native parity comparison in CI, auto-rerun baseline | ~200-300 |
| B3 | `nautilus-mass-batch-generator-integration` | Route Generator mass batch through Nautilus-native cache | ~300-400 |
| B4 | `nautilus-testnet-automation` | Automate testnet smoke checklist, add CI gate | ~200-300 |

B5 (real capital readiness) is **out of scope** for this program — deliberately blocked until testnet has sustained PnL evidence per `docs/STRATEGY_PROMOTION_WORKFLOW.md`.

### First Slice: B1 `promote-nautilus-native-default`

#### In Scope
- Change CLI default `--execution-mode` from `compat_fixed_slippage` to `nautilus_trade_fill`
- Remove `native_experimental=True` metadata from metrics (keep event tracking)
- Update `NautilusPanel.jsx` default selection and banner messaging
- Update docs: `CLAUDE.md`, `NAUTILUS_COMPLETION_PLAN.md`, `NAUTILUS_BACKTESTER_USAGE.md`
- Add CI gate: native determinism ×3 + at least one automated parity check (rerun compat baseline on same data)
- Keep `compat_fixed_slippage` as explicit `--execution-mode` fallback option
- Remove deprecated `--allow-native-experimental` flag entirely

#### Out of Scope (deferred to B2-B4)
- Mass batch / Generator integration (B3)
- Testnet automation (B4)
- Real capital path (B5 — future)
- Actor planner parity (keep full plan default; minimal plan stays experimental)
- L2 fill modeling (`nautilus_l2_fill`)
- Performance benchmark CI gates (B2)

## Capabilities

### Modified Capabilities
- `execution`: Default changes from `compat_fixed_slippage` to `nautilus_trade_fill`; `native_experimental` metadata removed; `--allow-native-experimental` flag removed
- `fidelity`: Add automated compat-vs-native parity check as part of CI gate suite
- `nautilus-native-metrics`: Remove `native_experimental` field from metrics output

### New Capabilities
- None (all required specs exist; this slice modifies defaults and removes flags)

## Approach

**Single-file change pattern per area:**
1. `scripts/run_backtest_nautilus.py` — change default, remove experimental flag, add parity auto-rerun
2. `backend_nautilus/signals/yaml_signal_strategy.py` — remove `native_experimental` emission
3. `frontend/src/components/NautilusPanel.jsx` — update default, update banner
4. `docs/` — update three docs
5. `backend_nautilus/tests/` — add parity gate CI test

**Key invariant preserved:** `compat_fixed_slippage` remains available as an explicit `--execution-mode` choice. It is no longer the default but is not removed.

**Fidelity rule:** The parity CI gate runs compat baseline + native on the same 1-day dataset and compares trade count, direction, and exit reason at bar granularity (±1 tolerance). This is the same structural parity defined in `paper-replay-parity/spec.md` but applied to backtest modes.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `scripts/run_backtest_nautilus.py` | Modified | Default execution mode, remove experimental flag, add parity auto-rerun |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modified | Remove `native_experimental` metadata emission |
| `frontend/src/components/NautilusPanel.jsx` | Modified | Default execution mode selector, banner text |
| `docs/CLAUDE.md` | Modified | Update project status, Nautilus default |
| `docs/NAUTILUS_COMPLETION_PLAN.md` | Modified | Mark items complete, update status table |
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | Modified | Update default mode, remove experimental references |
| `backend_nautilus/tests/test_parity_ci_gate.py` | New | Automated compat-vs-native parity CI test |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Native fill divergence on strategies with complex exit types (partial TP, trailing) | Medium | Parity gate tests on `diagnostic_vwap_tap_fidelity` strategy; expand coverage in B2 |
| Users with existing scripts relying on default compat mode | Low | `compat_fixed_slippage` remains explicit option; CLI prints mode used |
| 30-day PnL divergence between native and compat (only 1-day measured) | Medium | B1 includes 1-day parity; B2 extends to 30-day |
| Generator still on legacy cache after B1 | Low | Deferred to B3 explicitly; no regression |

## Rollback Plan

1. Revert `scripts/run_backtest_nautilus.py` default to `compat_fixed_slippage`
2. Restore `native_experimental` metadata in `yaml_signal_strategy.py`
3. Revert `NautilusPanel.jsx` default selector
4. All data files, cache, and recorded results remain valid — no schema changes

## Dependencies

- Nautilus venv at `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus` (required for CI gate)
- `diagnostic_vwap_tap_fidelity` strategy YAML (parity gate test fixture)
- aggTrades data for at least 1 day in `data/btcusdt/aggTrades/`

## Success Criteria

- [ ] `run_backtest_nautilus.py --info` shows `nautilus_trade_fill` as default
- [ ] Running without `--execution-mode` produces `result_class=VALIDATED` with native fills
- [ ] `compat_fixed_slippage` still works when explicitly specified
- [ ] CI parity gate passes: native and compat produce identical trade count, direction, exit reason on 1-day test
- [ ] No `native_experimental` field in metrics output
- [ ] Frontend NautilusPanel defaults to `nautilus_trade_fill`
- [ ] All existing tests pass (`pytest backend_nautilus/tests/`)

## PR / Review Strategy

**Delivery:** Single PR (~250-350 lines). Within 400-line budget.

| Work Unit | Files | Est. Lines |
|-----------|-------|------------|
| CLI default + flag removal | `run_backtest_nautilus.py` | ~80 |
| Strategy metadata cleanup | `yaml_signal_strategy.py` | ~20 |
| Frontend default + banner | `NautilusPanel.jsx` | ~40 |
| Docs update | 3 files | ~80 |
| Parity CI gate test | `test_parity_ci_gate.py` | ~60 |
| **Total** | | **~280** |

**Review order:** CLI changes first (core behavior), then strategy metadata, then frontend, then docs, then tests.
