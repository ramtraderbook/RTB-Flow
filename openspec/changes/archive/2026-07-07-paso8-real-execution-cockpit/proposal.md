# Proposal: Paso 8 — Real Execution (Mainnet) Cockpit, Complete-but-Gated

## Intent

Paso 8 delivers the mainnet execution engine (Step 5 of the promotion ladder) as a
COMPLETE module — backend wiring + operator cockpit — that ships **OFF by default and
cannot trade real money** until the operator clears a multi-step, evidence-backed gate.
Today mainnet is a documented BLOCKER (`assert_testnet_safe` hard-exits any non-testnet
env; `/start` never appends live flags). This closes the last rung so real capital is
*reachable but hard-gated*, preserving the inviolable backtest↔real fidelity rule: no
mainnet order flows without sustained-testnet evidence AND explicit separate enable.

## Scope

### In Scope
- **`assert_mainnet_safe(environment, evidence)`** — inverse guard: proceeds ONLY when env resolves to LIVE/mainnet AND `MAINNET_EXEC_ENABLED=true` AND a recorded sustained-testnet **evidence artifact** validates; hard-exits (code 2) otherwise. Never logs keys.
- **Separate env flags**: `MAINNET_EXEC_ENABLED`, `MAINNET_EXEC_DRY_RUN` (default off/dry_run) + tighter `MAINNET_MAX_POSITION_USDT` / `MAINNET_MAX_DAILY_LOSS_USDT` / `MAINNET_MAX_LEVERAGE`. NEVER shared with `TESTNET_*` vars.
- **`--real` / `--mainnet-exec` flag** in `run_live_nautilus.py` (implies mainnet market data) → mainnet `BinanceLiveExecClientFactory`, guarded by `assert_mainnet_safe` + ExecutionGate (mainnet caps) + `LiveRiskEngineConfig` backstop; defaults dry_run + disabled.
- **Real position reconciliation**: sibling of `_reconcile_paper_state` reads the real exchange portfolio to reconcile a mid-trade open position on restart (Case-2 resume Sandbox never exercises).
- **FastAPI**: kill-switch/flatten-all endpoint(s), ExecutionGate + account/balance/connection status reads, per-session start/stop with mode. HTTP MUST refuse mainnet launch (mainnet arming stays CLI-only + operator-confirmed).
- **Frontend cockpit**: mode selector (paper/testnet/real) with "type CONFIRM" hard guard + danger state for real; ExecutionGate arm/disarm + dry-run toggle + caps view; flatten-all panic button; risk-limit config UI; account/balance/connection + gate live-status panels.

### Out of Scope
- Any default that submits a real order (defaults stay disabled + dry_run).
- Defining the exact N-session evidence threshold (operator sets; gate reads the artifact).
- Multi-symbol / multi-account; changes to signal, indicator, or backtest paths.
- Native bracket exits on live (live stays legacy bar-close, unchanged).

## Capabilities

### New Capabilities
- `mainnet-execution-safety`: `assert_mainnet_safe`, mainnet env-var contract, evidence gate, mainnet ExecutionGate caps + RiskEngine backstop, real position reconciliation, HTTP-launch refusal.

### Modified Capabilities
- `execution`: add mainnet native-order lane (dry_run/disabled default) alongside paper/testnet.
- `testnet-execution-safety`: clarify strict `TESTNET_*` / `MAINNET_*` var separation invariant.
- `paper-session-control`: `/start` gains `mode` param; mainnet mode refused over HTTP.
- `ui-operator-contract`: cockpit mode selector, CONFIRM guard, kill-switch/flatten, risk + status panels.

## Approach

Defense-in-depth, inverted from the testnet slice. Mainnet is additive and multi-gated:
(1) env must resolve mainnet, (2) `MAINNET_EXEC_ENABLED`, (3) evidence artifact validates,
(4) ExecutionGate enabled + not dry_run, (5) RiskEngine backstop. Any gate failing → no
order (or hard-exit). The strategy native order path is unchanged; only client wiring +
caps differ. HTTP can monitor and flatten but cannot arm mainnet — launch stays CLI +
explicit operator confirmation.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/live/execution_gate.py` | Modified | `assert_mainnet_safe`, evidence check, mainnet caps |
| `backend_nautilus/live/config.py` | Modified | mainnet exec + gate fields |
| `scripts/run_live_nautilus.py` | Modified | `--real`/`--mainnet-exec`, mainnet client, reconciliation, guards |
| `backend_nautilus/api/live_routes.py` | Modified | mode param, kill-switch/flatten, gate/account status, mainnet HTTP refusal |
| `frontend/src/pages/NautilusLivePage.tsx` + `components/nautilus/*` | Modified | mode selector, CONFIRM, kill-switch, risk/status panels |
| `frontend/src/hooks/useNautilus*.ts` | Modified | gate/account/flatten wiring |
| `backend_nautilus/tests/*`, `frontend/src/**/*.test.tsx` | New | gate/refusal/reconciliation + cockpit tests |
| `docs/STRATEGY_PROMOTION_WORKFLOW.md`, `docs/NAUTILUS_STATUS.md` | Modified | Step 5 built-but-gated |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Real-capital leak (mainnet order without intent) | High | 5-gate chain; default disabled+dry_run; hard-exit on any gap; HTTP cannot arm |
| Var cross-wiring (testnet key → mainnet) | High | Strict `MAINNET_*`/`TESTNET_*` separation; no shared fallback; startup assertion |
| Evidence gate bypass | Med | Gate reads documented artifact; missing/invalid → hard-exit |
| Stale mid-trade position on restart | Med | Real portfolio reconciliation before arming |
| UI accidental real launch | Med | CONFIRM-typed guard + danger state; mainnet launch not exposed over HTTP |

## Rollback Plan

Additive: revert the PR. `--real`/`--mainnet-exec` is opt-in; without it paper/testnet
paths are byte-for-byte unchanged. No schema/data migration. Gate defaults (disabled +
dry_run) guarantee zero orders even if partially applied.

## Dependencies

- Operator-provisioned mainnet keys (`BINANCE_API_KEY/_SECRET`) — required only to actually run, not to merge.
- Recorded sustained-testnet evidence artifact (operator establishes threshold).
- `nautilus_trader` Binance adapter (installed, `.venv-nautilus`).

## Success Criteria

- [ ] `--real`/`--mainnet-exec` wires mainnet client behind `assert_mainnet_safe`; paper/testnet unchanged without it.
- [ ] Defaults (disabled + dry_run, no `MAINNET_EXEC_ENABLED`, no evidence) → zero orders; unit tests prove each gate blocks.
- [ ] Non-mainnet env or missing evidence/enable → hard exit (code 2), no node built, keys never logged.
- [ ] Mainnet launch refused over HTTP; kill-switch/flatten-all + gate/account status endpoints work for all modes.
- [ ] Real position reconciliation resumes a mid-trade open position on restart.
- [ ] Cockpit: mode selector + CONFIRM guard + danger state; kill-switch, risk-limit, account/balance/connection, gate live-status panels functional and tested.
