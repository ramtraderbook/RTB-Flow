# Proposal: Nautilus Testnet Execution Readiness (SDD-4 / WU 4.5)

## Intent

SDD-3 closed the fidelity loop (backtest ≡ paper ≡ replay) using the Sandbox exec client. The next step toward real capital is to route the SAME strategy + native order path to Binance USD-M Futures **TESTNET**, behind a safety layer — without ever risking mainnet funds. The operator does NOT yet hold Futures testnet keys (only Spot), so this slice ships a fully mergeable, risk-free SCAFFOLD: defaults submit NO orders; running against testnet is a documented operator step once keys are provisioned.

## Scope

### In Scope
- **Exec client swap** behind `--testnet-exec` in `run_live_nautilus.py`: `BinanceExecClientConfig(USDT_FUTURES, TESTNET, futures_leverages={"BTCUSDT": leverage})` + `BinanceLiveExecClientFactory`. Keys passed explicitly from `os.getenv`. Remove/condition the paper instrument pre-seed for the live path.
- **Safety (Option D)**: Nautilus `LiveRiskEngineConfig` backstop (rate + notional caps, `bypass` never True) + new `backend_nautilus/live/execution_gate.py::ExecutionGate` (`enabled=False`, `dry_run=True` defaults, `max_position_usdt`, `max_daily_loss_usdt` kill switch, `allowed_symbols` whitelist, leverage guard). Checked at the 2 `submit_order` sites in `yaml_signal_strategy.py`.
- **Real-capital block**: hard startup assertion `environment==TESTNET`; mainnet keys → hard exit before node build. Keys never logged.
- **Tests**: `test_execution_gate.py` (CI, no network) + `test_testnet_smoke.py` skipif-no-keys (operator step).
- **.env / docs**: document `BINANCE_FUTURES_TESTNET_API_KEY/_SECRET`, `TESTNET_EXEC_ENABLED`, `TESTNET_EXEC_DRY_RUN`.

### Out of Scope
- Mainnet / real capital (blocked by defaults + TESTNET assertion).
- WU 4.6 (paper→live promotion doc) — separate slice after.
- Phase 5 L2/depth fills (tech debt, engram #1469).
- Mid-trade-restart reconciliation of in-memory position model (documented non-goal).
- Any signal/indicator logic change; `compat_fixed_slippage` untouched.

## Capabilities

### New Capabilities
- `testnet-execution-safety`: testnet exec client wiring, ExecutionGate business-logic guard, Nautilus RiskEngine backstop, TESTNET assertion, env-var contract, smoke + gate tests.

### Modified Capabilities
- None (native order path unchanged; paper/backtest execution requirements unaffected).

## Approach

Defense-in-depth (Option D): the Nautilus RiskEngine is a framework backstop that cannot be bypassed from Python; the `ExecutionGate` enforces business rules (enable, dry-run, position/daily-loss/whitelist/leverage). Both default to "submit nothing." The exec client is swapped by config only — the strategy's `_submit_native_entry/_submit_native_exit` are unchanged, so fidelity holds. The `--testnet-exec` flag is additive; the existing paper (Sandbox) path keeps working without it.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/live/execution_gate.py` | New | ExecutionGate class + invariants |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modified | gate checks at 2 submit sites + config field |
| `backend_nautilus/live/config.py` | Modified | testnet exec + gate fields |
| `scripts/run_live_nautilus.py` | Modified | `--testnet-exec`, client swap, RiskEngine, TESTNET assertion, pre-seed condition |
| `backend_nautilus/tests/test_execution_gate.py` | New | unit tests (CI) |
| `backend_nautilus/tests/test_testnet_smoke.py` | New | skipif-no-keys (operator) |
| `.env` guide / docs | Modified | new env vars |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Real-capital leak via mainnet keys | High | Hard `environment==TESTNET` assertion → exit before build; never log keys |
| Endpoint ambiguity (demo-fapi vs legacy) | Med | Default Nautilus `demo-fapi.binance.com`; allow URL override; document |
| Missing Futures testnet env var → ValueError | Med | Pass keys explicitly from `os.getenv`; clear startup error |
| Instrument pre-seed conflict | Med | Remove/condition pre-seed on live path |
| `reduce_only` rejection on demo | Med | Allow `use_reduce_only=False` toggle |
| Leverage defaults to exchange default | Med | Set `futures_leverages={"BTCUSDT": leverage}` explicitly |
| Mid-trade restart position stale | Low | Documented non-goal this slice |

## Rollback Plan

Pure additive: revert the single PR. The `--testnet-exec` flag is opt-in; without it the Sandbox paper path is byte-for-byte unchanged. No data migration, no schema change. ExecutionGate defaults guarantee no orders even if partially applied.

## Dependencies

- `nautilus_trader` Binance adapter (already installed, `.venv-nautilus` 3.14).
- Operator-provisioned `BINANCE_FUTURES_TESTNET_API_KEY/_SECRET` required ONLY to actually run testnet (not to merge).

## Success Criteria

- [ ] `--testnet-exec` wires `BinanceExecClientConfig(TESTNET)` + factory; paper path still works without the flag; native order path unchanged.
- [ ] ExecutionGate defaults `enabled=False` + `dry_run=True` → no order submitted; unit tests prove disabled/dry-run/over-position/non-whitelisted/daily-loss-kill all block.
- [ ] Hard TESTNET assertion: mainnet target → hard exit, no node built; keys never logged.
- [ ] `LiveRiskEngineConfig` backstop configured (rate + notional), `bypass` never True.
- [ ] Smoke test skipif-no-keys (not CI); gate unit tests run in CI without network.
- [ ] No signal/indicator change; `compat_fixed_slippage` untouched; paper/backtest unaffected.
