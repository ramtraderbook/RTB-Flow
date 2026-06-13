# Delta Spec: paper-execution (nautilus-paper-native-same-path)
**Change**: nautilus-paper-native-same-path  
**Domain**: paper-execution (modified)  
**Type**: delta (closure + explicitness; 0 new capabilities)
**Source**: engram sdd/nautilus-paper-native-same-path/spec (hybrid sidecar)

## Purpose
Paper sessions MUST launch with explicit `execution_mode="nautilus_trade_fill"` (native Sandbox path). LiveConfig declares it; CLI/routes surface+default it; "paper via TradeSimulator" language is purged or marked "legacy compat—not for paper". Replay-parity gate is reinforced as acceptance that paper uses the identical native path validated in backtest. Roadmap Phase 4 marked complete.

## MODIFIED Requirements — paper-execution

### Requirement: Paper Fills Come From Native Execution Path (nautilus_trade_fill), Not TradeSimulator
When paper starts (CLI or `/start`), `execution_mode` MUST be `"nautilus_trade_fill"`. ALL fills MUST come from `SandboxExecutionClient`/`SimulatedExchange` events (`OrderFilled`/`Position*`). `TradeSimulator` methods MUST NOT run in paper path. Mode MUST log at startup; `strategy._sim` MUST be None.

(Previously: mode implicit; docs still referenced TradeSimulator for paper.)

#### Scenario: Paper launch logs native mode and _sim=None
- GIVEN paper start (default or `--execution-mode nautilus_trade_fill`)
- WHEN strategy initializes
- THEN logs show `execution_mode=nautilus_trade_fill` + "started"
- AND `getattr(strategy, "_sim", "MISSING")` is `None`

#### Scenario: Snapshot uses native ledger only
- GIVEN paper session with native fills
- WHEN snapshot/heartbeat reads capital/trades/position
- THEN values from `_native_current_equity` / `native_trades_for_metrics()` / `_native_ledger`
- AND no `_sim` reads in paper snapshot path

(Initial account, equity roll, partials, stale-HOLD, no wall-clock in decisions, .venv-nautilus smoke carried from base spec.)

### Requirement: LiveConfig + CLI + Routes Declare and Enforce Native Default
`LiveConfig` MUST add `execution_mode: str = "nautilus_trade_fill"`, `live_mode: bool = True`. Module docstring MUST state paper default=native; TradeSimulator=legacy for backtest only.

`run_live_nautilus.py` MUST parse `--execution-mode` (default native) and pass to `YAMLSignalStrategyConfig`.

`live_routes.py` `/start` (paper) MUST append `--execution-mode nautilus_trade_fill`; MUST NOT emit `--testnet*` for paper.

(Previously: no field/arg; routes did not surface mode.)

#### Scenario: LiveConfig default + docstring
- GIVEN `LiveConfig()` for paper
- WHEN inspected
- THEN `execution_mode == "nautilus_trade_fill"`
- AND docstring says "native canonical for paper" + "TradeSimulator legacy/compat only"

#### Scenario: API paper start forces native (no testnet leak)
- GIVEN POST /live/start paper
- WHEN argv built
- THEN contains `--execution-mode nautilus_trade_fill`
- AND no `--testnet*` flags

## Hard Constraints / Invariants (carried)
1. Fidelity: `nautilus_trade_fill` code path identical paper (TradingNode) ↔ backtest (BacktestEngine). No `if paper_mode` / `_sim` branches in strategy/indicators.
2. No wall-clock in decision path (time.* / datetime.now forbidden except inside exec client for timestamps).
3. TradeSimulator kept for backtest regression; MUST NOT activate for paper.
4. Tests: .venv-nautilus only; not collected by default pytest.

## Acceptance Criteria (map 1:1 to proposal success)
- Paper start logs `execution_mode=nautilus_trade_fill` + started; `_sim` is None.
- Snapshot capital from `_native_current_equity`, trades from `native_trades_for_metrics()` (no _sim in paper path).
- 1-day seeded paper + stop → live_capture; replay on same YAML/capital/leverage → structural match (count/dir/exit/bar±1); gate passes.
- `pytest backend_nautilus/tests/test_paper_smoke.py -q --tb=line` (under .venv-nautilus) passes.
- "paper via TradeSimulator" language gone from 4 files + roadmap (or legacy-annotated "not for paper"). (historical record pre-jd-fix)
- `LiveConfig` + docstring document `execution_mode` + "paper default native".
- Backtest default unchanged (compat stays for legacy harnesses).

**Delta ready for merge into main `openspec/specs/paper-execution/spec.md`.**
