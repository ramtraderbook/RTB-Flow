# Tasks: Nautilus Testnet Execution Readiness (SDD-4 / WU 4.5)

> Spec: `testnet-execution-safety` · Design ADR-1..5 · Strict TDD

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~340 (gate ~80, gate tests ~120, seam ~15, script ~60, config ~20, smoke ~30, docs ~15) |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | ask-on-risk |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: stacked-to-main
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | All WU 4.5 changes | PR 1 | Gate + seam + wiring + tests — single PR within budget |

---

## Phase 1: Gate Unit Tests — RED (write failing tests first)

> Spec requirement: Gate Unit Tests Run in CI; Smoke Test Skipped Without Keys

- [x] 1.1 Create `backend_nautilus/tests/test_execution_gate.py` with all CI-runnable unit tests (no network):
  - `test_disabled_gate_blocks_entry` — `enabled=False` → `allow_entry` returns False, WARNING logged
  - `test_disabled_gate_blocks_exit` — `enabled=False` → `allow_exit` returns False
  - `test_dry_run_blocks_entry_logs_intent` — `enabled=True, dry_run=True` → returns False, WARNING contains symbol+side+qty
  - `test_enabled_live_gate_allows_entry` — `enabled=True, dry_run=False`, all caps OK → returns True
  - `test_position_cap_blocks_over_notional` — notional > max_position_usdt → False, reason `over_position_cap`
  - `test_kill_switch_latches_on_daily_loss` — cumulative loss >= max_daily_loss_usdt → `enabled` flips False, _tripped=True, subsequent calls block with `kill_switch_triggered`
  - `test_exit_allowed_after_kill_switch` — `allow_exit` returns True even after trip (flatten losing position)
  - `test_symbol_not_in_whitelist_blocks` — symbol outside allowed_symbols → False, reason `symbol_not_allowed`
  - `test_leverage_exceeds_max_blocks` — leverage > max_leverage → False
  - `test_assert_testnet_safe_passes_testnet` — `assert_testnet_safe(BinanceEnvironment.TESTNET)` does NOT raise/exit
  - `test_assert_testnet_safe_exits_on_live` — `assert_testnet_safe(BinanceEnvironment.LIVE)` calls `sys.exit(2)` (monkeypatch)
- [x] 1.2 Confirm tests are COLLECTED but FAIL: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_execution_gate.py -v --tb=no 2>&1 | head -40` — expect `ImportError` or `ModuleNotFoundError` for `execution_gate`.

---

## Phase 2: ExecutionGate Implementation — GREEN

> Spec requirements: ExecutionGate Defaults Block All Order Submission · Position Cap / Kill Switch / Whitelist / Leverage Guard · Real-Capital Block

- [x] 2.1 Create `backend_nautilus/live/execution_gate.py`:
  - Dataclass or class with fields: `enabled=False`, `dry_run=True`, `max_position_usdt: float`, `max_daily_loss_usdt: float`, `allowed_symbols: frozenset = frozenset({"BTCUSDT-PERP.BINANCE"})`, `max_leverage: int = 5`, `session_start_equity: float = 0.0`, `_tripped: bool = False` (private latch).
  - `allow_entry(*, symbol, notional_usdt, leverage, current_equity) -> bool` — check order per design (not-enabled → tripped → kill-switch latch → whitelist → leverage → notional → dry_run → True); every block logs `WARNING` with reason string; never log key values.
  - `allow_exit(*, symbol) -> bool` — True when `enabled and not dry_run` even after trip; dry_run → log intent + False; not enabled → False.
  - Module-level pure function `assert_testnet_safe(environment) -> None` — asserts `environment == BinanceEnvironment.TESTNET`; on mismatch logs error (no key values) and calls `sys.exit(2)`.
- [x] 2.2 Add `backend_nautilus/live/__init__.py` export for `ExecutionGate` if the `live/` package does not yet export it.
- [x] 2.3 Run gate tests GREEN: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_execution_gate.py -v` — all 11 tests must pass.

---

## Phase 3: Strategy Seam — RED then GREEN

> Spec requirement: ExecutionGate Defaults Block All Order Submission (seam sites)
> Design: ADR-1, seam edits in `yaml_signal_strategy.py`

- [x] 3.1 Write failing integration test in `backend_nautilus/tests/test_execution_gate.py` (append):
  - `test_seam_gate_false_does_not_call_submit_order` — instantiate a mocked `YAMLSignalStrategy` with `execution_gate=ExecutionGate(enabled=False)`, call `_submit_native_entry` with a mocked `submit_order`, assert `submit_order` was NOT called and position lock was released.
  - Run: expect failure (field not yet on config / check not in strategy).
- [x] 3.2 Add `execution_gate: Optional[ExecutionGate] = None` field to `YAMLSignalStrategyConfig` in `backend_nautilus/strategies/yaml_signal_strategy.py` (~line 116). Import `ExecutionGate` from `backend_nautilus.live.execution_gate`.
- [x] 3.3 In `_submit_native_entry` (~line 613), before `submit_order`: `if self._config.execution_gate and not self._config.execution_gate.allow_entry(...):` → release `_current_position` + `_pending_native_entry` locks, `return False`.
- [x] 3.4 In `_submit_native_exit` (~line 617), at the top before `close_all_positions` and `submit_order`: `if self._config.execution_gate and not self._config.execution_gate.allow_exit(...):` → `return`.
- [x] 3.5 Run seam test GREEN: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_execution_gate.py -v` — all tests (including new seam test) must pass.

---

## Phase 4: Script Wiring + Config

> Spec requirements: Exec Client Swaps on --testnet-exec Flag · Nautilus RiskEngine Backstop Always Configured
> Design: ADR-2, ADR-3, ADR-4, ADR-5

- [x] 4.1 Update `backend_nautilus/live/config.py`: add fields `testnet_exec: bool = False`, `exec_enabled: bool = False` (from env `TESTNET_EXEC_ENABLED`), `exec_dry_run: bool = True` (from env `TESTNET_EXEC_DRY_RUN`), `max_position_usdt: float = 500.0`, `max_daily_loss_usdt: float = 50.0`, `use_reduce_only: bool = True`. Use `pydantic-settings` or existing config pattern.
- [x] 4.2 Add `--testnet-exec` flag to `scripts/run_live_nautilus.py` `argparse` section; flag auto-implies `--testnet` (set `args.testnet = True` if `args.testnet_exec`).
- [x] 4.3 In `run_live_nautilus.py`, after arg parse: read `api_key = os.getenv("BINANCE_FUTURES_TESTNET_API_KEY")` and `api_secret = os.getenv("BINANCE_FUTURES_TESTNET_API_SECRET")` explicitly (only on `--testnet-exec` branch); add hard exit if either is None.
- [x] 4.4 Call `assert_testnet_safe(BinanceEnvironment.TESTNET)` immediately before `TradingNode(...)` build in the `--testnet-exec` branch (ADR-4).
- [x] 4.5 Build testnet exec client config in `run_live_nautilus.py` when `--testnet-exec`: `BinanceExecClientConfig(account_type=BinanceAccountType.USDT_FUTURES, environment=BinanceEnvironment.TESTNET, api_key=api_key, api_secret=api_secret, futures_leverages={"BTCUSDT": args.leverage}, use_reduce_only=live_config.use_reduce_only)` + set factory to `BinanceLiveExecClientFactory` (ADR-3).
- [x] 4.6 Add `LiveRiskEngineConfig(bypass=False, max_order_submit_rate="5/00:00:01", max_notional_per_order={"BTCUSDT-PERP.BINANCE": int(live_config.max_position_usdt)})` to `TradingNodeConfig.risk_engine` ONLY in the `--testnet-exec` branch; paper path gets no `risk_engine` override (ADR-2).
- [x] 4.7 Wrap the instrument pre-seed block (`make_instrument(...)` + `node.kernel.cache.add_instrument(...)`, ~lines 928–936) in `if not args.testnet_exec:` (ADR-5).
- [x] 4.8 Build `ExecutionGate(enabled=live_config.exec_enabled, dry_run=live_config.exec_dry_run, max_position_usdt=live_config.max_position_usdt, max_daily_loss_usdt=live_config.max_daily_loss_usdt)` and inject it into `YAMLSignalStrategyConfig.execution_gate` when `--testnet-exec`.

---

## Phase 5: Smoke Test + Docs

> Spec requirement: Gate Unit Tests Run in CI; Smoke Test Skipped Without Keys

- [x] 5.1 Create `backend_nautilus/tests/test_testnet_smoke.py`:
  - Decorate with `@pytest.mark.skipif(not os.getenv("BINANCE_FUTURES_TESTNET_API_KEY"), reason="testnet keys absent")`.
  - Single test `test_testnet_connect_fill_close` — operator smoke: connect, place 1 LONG, wait `on_position_opened`, exit, wait `on_position_closed`, assert `realized_pnl` is non-null, assert no orphan fills.
  - File MUST NOT be in `pytest.ini` default `testpaths` (`backend/tests`); use `backend_nautilus/tests/` which is already outside the default scope.
  - Confirm skip behavior: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_testnet_smoke.py -v` without key set → `SKIPPED`.
- [x] 5.2 Update `.env.example` (or create if absent at repo root): add `BINANCE_FUTURES_TESTNET_API_KEY=`, `BINANCE_FUTURES_TESTNET_API_SECRET=`, `TESTNET_EXEC_ENABLED=false`, `TESTNET_EXEC_DRY_RUN=true`.
- [x] 5.3 Append a "Testnet Execution (WU 4.5)" section to `docs/NAUTILUS_BACKTESTER_USAGE.md` or the relevant nautilus doc: required env vars, `--testnet-exec` usage, gate defaults, operator smoke checklist (set keys → set `TESTNET_EXEC_ENABLED=true` + `DRY_RUN=false` → run → verify fill + close).
- [x] 5.4 Final CI gate check: run all gate+seam tests via venv: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_execution_gate.py -v` — all green, no network calls.
