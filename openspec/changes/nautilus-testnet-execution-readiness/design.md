# Design: Nautilus Testnet Execution Readiness (SDD-4 / WU 4.5)

## Technical Approach

Route the SAME strategy + native order path (`_submit_native_entry`/`_submit_native_exit`)
to Binance USD-M Futures **TESTNET** behind defense-in-depth safety, with defaults that
submit NO orders. The exec client is swapped by config only (`--testnet-exec`); the Sandbox
paper path stays byte-for-byte unchanged when the flag is absent. Two safety layers:
(1) Nautilus `LiveRiskEngineConfig` framework backstop (unbypassable from Python), and
(2) a new `ExecutionGate` business-rules guard consulted at the 2 strategy submit sites.
Signal/indicator logic and `compat_fixed_slippage` are untouched — fidelity holds.

This is a risk-free SCAFFOLD: `ExecutionGate` defaults `enabled=False` + `dry_run=True`, so
even with the flag set nothing submits until an operator explicitly opts in. Operator has no
Futures testnet keys yet; a real run is a documented operator step later. CI runs gate unit
tests with no network; the smoke test is `skipif-no-keys`.

## Architecture Decisions

### ADR-1: ExecutionGate as standalone config-driven component
**Choice**: New `backend_nautilus/live/execution_gate.py::ExecutionGate` (frozen-ish dataclass +
methods), injected via `YAMLSignalStrategyConfig.execution_gate: Optional[ExecutionGate] = None`.
**Alternatives**: inline checks in strategy methods (Option 2 — mixes concerns, hard to test);
RiskEngine only (Option 1 — no kill switch / dry-run / enable flag).
**Rationale**: clean SRP, unit-testable without a Nautilus kernel, additive. `None` default
means backtest/paper paths get zero behaviour change (gate never constructed there).

### ADR-2: Defense in depth — RiskEngine backstop + ExecutionGate
**Choice**: Add `LiveRiskEngineConfig(max_order_submit_rate="5/00:00:01",
max_notional_per_order={"BTCUSDT-PERP.BINANCE": 500})` to `TradingNodeConfig.risk_engine`
ONLY on the `--testnet-exec` path; `bypass` never True. ExecutionGate handles business rules.
**Alternatives**: single layer.
**Rationale**: RiskEngine cannot be bypassed from Python (true framework backstop); ExecutionGate
covers what Nautilus lacks (enable flag, dry-run, daily-loss kill switch, symbol whitelist,
leverage guard). No overlap. Paper path keeps no risk_engine override → unchanged.

### ADR-3: Exec client swap by config behind `--testnet-exec`
**Choice**: When `--testnet-exec` set, build
`BinanceExecClientConfig(account_type=USDT_FUTURES, environment=TESTNET,
futures_leverages={"BTCUSDT": args.leverage}, use_reduce_only=<configurable>)` + register
`BinanceLiveExecClientFactory` instead of the Sandbox config/factory. Keys passed EXPLICITLY via
`os.getenv("BINANCE_FUTURES_TESTNET_API_KEY"/"_API_SECRET")` (never the soft-lookup, never mainnet
vars). `--testnet-exec` implies/requires `--testnet`.
**Alternatives**: rely on adapter's `_get_credential_soft` env auto-resolution.
**Rationale**: soft-lookup raises `ValueError` on missing futures keys at build time; explicit
getenv lets us emit a clear hard-exit and guarantees mainnet keys never reach this path.
`futures_leverages` set explicitly so leverage isn't the exchange default (e.g. 20x).
`use_reduce_only` configurable because demo-fapi may reject reduce-only.

### ADR-4: Hard TESTNET assertion is the real-capital block
**Choice**: Pure importable `execution_gate.assert_testnet_safe(environment)` called in
`run_live_nautilus.py` immediately BEFORE `TradingNode(config=...)` build when `--testnet-exec`.
It asserts `environment == BinanceEnvironment.TESTNET` and that the exec config env is TESTNET;
on any mainnet/LIVE value → log error (no keys) and `sys.exit(2)` before any node is built.
**Rationale**: single chokepoint; hard-exit before connect means real orders can never fire on
mainnet. Keeping it a pure function makes it CI-testable without importing the heavy script.

### ADR-5: Condition the paper instrument pre-seed off the live exec path
**Choice**: Wrap the `make_instrument(...)` + `node.kernel.cache.add_instrument(...)` pre-seed
(run_live_nautilus.py ~928-936) in `if not args.testnet_exec:`. On testnet-exec,
`BinanceFuturesInstrumentProvider` fetches the real instrument on connect.
**Rationale**: pre-seed exists for Sandbox fee embedding; with a live client it would conflict
with the exchange-fetched definition (fee-model mismatch / init error).

## Data Flow

    .env (TESTNET_EXEC_ENABLED/DRY_RUN, FUTURES_TESTNET keys, caps)
        │  run_live_nautilus.py --testnet-exec
        ▼
    assert_testnet_safe(env) ──(mainnet)──► sys.exit(2)  [no node built]
        │ (TESTNET ok)
        ▼
    BinanceExecClientConfig(TESTNET) + BinanceLiveExecClientFactory
    + LiveRiskEngineConfig backstop  ──► TradingNode.build()
        │
        ▼
    ExecutionGate(enabled,dry_run,caps) ──► YAMLSignalStrategyConfig.execution_gate
        │
    signal ─► _submit_native_entry ─► gate.allow_entry(symbol,notional,lev,equity)
                                        │  block/dry-run → return False (NO submit)
                                        │  allow        → submit_order()
                                        ▼
                              RiskEngine (rate + notional) ─► Binance TESTNET fill

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/live/execution_gate.py` | Create | `ExecutionGate` class + `assert_testnet_safe()` |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modify | Add `execution_gate` config field; gate check at `_submit_native_entry` (~613) and top of `_submit_native_exit` (~617) |
| `backend_nautilus/live/config.py` | Modify | Add `testnet_exec`, `exec_enabled`, `exec_dry_run`, `max_position_usdt`, `max_daily_loss_usdt`, `use_reduce_only` fields |
| `scripts/run_live_nautilus.py` | Modify | `--testnet-exec` flag, exec-client swap, gate build + inject, RiskEngine, TESTNET assertion, pre-seed condition |
| `backend_nautilus/tests/test_execution_gate.py` | Create | CI unit tests (no network) |
| `backend_nautilus/tests/test_testnet_smoke.py` | Create | `skipif-no-keys` operator smoke |
| `.env` / docs | Modify | Document 2 futures-testnet keys + 2 toggles + caps |

## Interfaces / Contracts

```python
# backend_nautilus/live/execution_gate.py
@dataclass
class ExecutionGate:
    enabled: bool = False          # TESTNET_EXEC_ENABLED; real submit ONLY if True
    dry_run: bool = True           # TESTNET_EXEC_DRY_RUN; if True log intent, return False
    max_position_usdt: float = 0.0 # hard notional cap (must be < capital)
    max_daily_loss_usdt: float = 0.0
    allowed_symbols: frozenset[str] = frozenset({"BTCUSDT-PERP.BINANCE"})
    max_leverage: int = 5
    session_start_equity: float = 0.0
    _tripped: bool = field(default=False, init=False)  # kill-switch latch

    def allow_entry(self, *, symbol, notional_usdt, leverage, current_equity) -> bool: ...
    def allow_exit(self, *, symbol) -> bool: ...

def assert_testnet_safe(environment) -> None:  # raises/sys.exit on mainnet
```

`allow_entry` check order (each block logs WARNING with reason, never keys):
1. `not enabled` → block. 2. `_tripped` → block.
3. kill-switch: `session_start_equity - current_equity >= max_daily_loss_usdt` → set
   `enabled=False`, `_tripped=True`, block (latched for session).
4. `symbol not in allowed_symbols` → block. 5. `leverage > max_leverage` → block.
6. `notional_usdt > max_position_usdt` → block.
7. `dry_run` → log intended order, return False (no submit).
8. else return True.

`allow_exit`: exits reduce risk → return True when `enabled and not dry_run` EVEN after a
kill-switch trip (lets a losing position be flattened); `dry_run` → log + False; `not enabled`
→ False. Gate seam returns early (no `submit_order`/`close_all_positions`) when it returns False.
When `execution_gate is None` (paper/backtest) both seams behave exactly as today.

Current equity at the seams reuses `self._native_current_equity` (already rolling, updated in
`on_position_closed` ~844). No new equity plumbing.

## Testing Strategy

| Layer | What to Test | Approach |
|-------|-------------|----------|
| Unit (CI) | Gate: disabled-blocks, dry-run-no-submit, over-position, non-whitelist, over-leverage, daily-loss kill latch, exit-allowed-after-trip | `test_execution_gate.py`, pure, no network |
| Unit (CI) | `assert_testnet_safe`: passes on TESTNET, raises/exits on LIVE/DEMO | same file, pure function |
| Integration | Seam wiring: gate returns False → strategy does NOT call submit (mock `submit_order`) | gate-injected strategy unit test |
| Smoke (operator) | Connect testnet, submit/fill/close 1 trade, ledger records realized_pnl, no orphan fills | `test_testnet_smoke.py` `@pytest.mark.skipif(no keys)` |

strict_tdd: write failing gate tests first. Run with `.venv-nautilus` (Python 3.14).

Operator smoke sequence (documented): set 2 futures-testnet keys + `TESTNET_EXEC_ENABLED=true`
+ `TESTNET_EXEC_DRY_RUN=false`; run `--testnet-exec`; verify AccountState on connect → forced/real
LONG fill → `on_position_opened` → exit → `on_position_closed` with non-null `realized_pnl` →
`native_orphan_fills` empty. Gotchas: reduce-only may be rejected on demo-fapi (toggle
`use_reduce_only=False`); leverage must be set via `futures_leverages`; endpoint defaults to
`demo-fapi.binance.com` with optional base-URL override.

## Migration / Rollout

No migration. Pure additive single PR (~350 lines, within 400 budget — flag a split if it grows).
Rollback = revert the PR; without `--testnet-exec` the Sandbox paper path is unchanged. Gate
defaults guarantee zero orders even if partially applied.

## Open Questions

- [ ] Confirm `demo-fapi.binance.com` is the correct auth endpoint for the operator's eventual
      futures-testnet keys (credential/docs lookup, not a code blocker).
- [ ] Decide whether `--testnet-exec` should hard-require `--testnet` or auto-imply it (lean:
      auto-imply + assert).
