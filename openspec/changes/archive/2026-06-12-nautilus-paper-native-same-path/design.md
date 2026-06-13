# Design: nautilus-paper-native-same-path (Paper Native Execution — Same Path as Backtest)

**Note**: Per persistence-contract and user instruction, primary persistence is engram (topic sdd/nautilus-paper-native-same-path/design). This file is side-effect for openspec/hybrid visibility only; authoritative is the mem_save below.

## Technical Approach

Minimal explicit threading (proposal Option B): make `execution_mode` and `live_mode` first-class on `LiveConfig`, surface via `--execution-mode` (default `nautilus_trade_fill`) in CLI and routes, pass through `_build_actors_and_strategy` → `YAMLSignalStrategyConfig`. Native branch (already wired: `_sim=None`, Sandbox factory by exact `__name__`, native ledger, publisher guard) becomes the declared default for all paper launches. Testnet-exec lane untouched. Replay-parity (LiveTradeRecorder + `test_paper_parity`) is the gate, not modified.

Matches project pattern of "slices" (prior nautilus-paper-live-same-path) + explicit config over hardcode (see BacktestConfig usage in backtest paths).

## Architecture Decisions

### Decision: LiveConfig as canonical carrier for paper execution_mode (vs. hardcode or BacktestConfig reuse)

**Choice**: Add `execution_mode: str = "nautilus_trade_fill"` and `live_mode: bool = True` to `LiveConfig` (backend_nautilus/live/config.py); construct LiveConfig for the paper path (outside the testnet_exec if, or always); thread to builder.

**Alternatives considered**:
- Hardcode inside _build (current de-facto): rejected — fragile per explore, no audit in logs/CLI/routes.
- Put mode only on BacktestConfig (passed as sim_config): rejected — LiveConfig is the "live orchestrator" analogue; mixing would confuse testnet vs paper concerns.
- Dual-mode runtime switch without config: rejected — violates "explicit" and fidelity rule (one path).

**Rationale**: LiveConfig already exists for paper-adjacent params (testnet fields, state_file, heartbeat); extending it makes paper config self-describing. Matches "LiveConfig (orchestrator/config for paper)" in proposal. Low diff, high auditability. Backtest keeps its own defaults (compat bridge).

### Decision: CLI/routes surface the flag (pass-through, not new behavior)

**Choice**: Parser already has `--execution-mode` (default native); thread `args.execution_mode` to _build call and LiveConfig. In live_routes.py `/start`, append `--execution-mode nautilus_trade_fill` (hard value for paper safety boundary).

**Alternatives considered**:
- Hide the flag for paper (force native in routes only): rejected — operator/ logs must see the value; "visible in logs/CLI" is success criterion.
- Allow operator to pass compat for paper via UI: rejected — fidelity rule #1; routes enforce native, CLI help documents paper default.

**Rationale**: Parser exists; routes is the single place paper cmds are built (safety comments already there). Explicit in cmd makes `ps` / session.log show the intent. Zero change to testnet-exec safety (never emits testnet* for paper).

### Decision: No change to strategy runtime or parity gate

**Choice**: YAMLSignalStrategy already routes on `if exec_mode == "nautilus_trade_fill": self._sim = None else: TradeSimulator`. Publisher (in runner) and on_stop already guard on `getattr(self._strategy, "_sim", None) is None`. Reference `test_paper_parity` + LiveTradeRecorder as the acceptance; no new tests.

**Alternatives considered**:
- Add more asserts in design: rejected — skill says "no new tests unless gap"; proposal says "verify only".
- Remove compat path entirely: rejected — out of scope (rollback bridge + backtest harnesses).

**Rationale**: Heavy lifting landed in prior SDD. This change is "declare + explicit + cleanup". Gate (replay live_capture → run_backtest_nautilus with same YAML/capital) stays the structural proof of same-path.

## Data Flow

```
CLI (run_live_nautilus.py:parse_args) or
routes (live_routes.py:/start → Popen cmd)
    │
    │ --execution-mode nautilus_trade_fill  (or from body)
    ▼
LiveConfig(execution_mode=..., live_mode=True, capital=..., ...)   ← new for paper path
    │
    │ (testnet_exec if: adds exec_* fields; else: paper defaults)
    ▼
_build_actors_and_strategy(..., execution_mode=lc.execution_mode, live_mode=True, sim_config=BacktestConfig(...))
    │
    ▼
YAMLSignalStrategyConfig(execution_mode=..., live_mode=..., backtest_config=...)
    │
    ▼
YAMLSignalStrategy.__init__ / on_start
    if "nautilus_trade_fill":
        self._sim = None
        self._native_ledger = ...
        # submit_order → SandboxExecutionClient → SimulatedExchange events
    else:
        self._sim = TradeSimulator(...)
    │
    ├── on_order_filled (native) → _native_ledger
    ├── _submit_native_exit etc.
    │
    ▼
_PublisherThread / heartbeat (runner)
    if getattr(strategy, "_sim", None) is None:
        capital = strategy._native_current_equity
        trades = strategy.native_trades_for_metrics()
    else:
        ... compat
    │
    ▼
LiveTradeRecorder (side-car) → live_capture parquet
    │
    (post-stop) run_backtest_nautilus( same YAML + capital, same data window )
        → parity gate (count/dir/exit_reason seq ±1 bar)
```

Integration points: TradingNode + SandboxLiveExecClientFactory (exact __name__ hack, documented in sandbox_factory.py), NativeEventLedger, ExitManager (reused for native exits), _save_state (now from native equity).

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/live/config.py` | Modify | Add `execution_mode` + `live_mode` fields to dataclass; rewrite module + class docstring (remove "via TradeSimulator" legacy language; state paper defaults to native). |
| `scripts/run_live_nautilus.py` | Modify | Thread `args.execution_mode` + live_mode=True into LiveConfig construction (paper path) and _build call; extend _build signature; update top docstring + publisher comments + the hardcoded log line inside builder. Move/always-create LiveConfig for paper. |
| `backend_nautilus/api/live_routes.py` | Modify | In `/start`, append `--execution-mode nautilus_trade_fill` to cmd list (after leverage); update module docstring to mention explicit mode. |
| `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` | Modify | Mark "Paper/live same-path gate (Phase 4)" as DONE; annotate with this change; update status matrix row. |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Doc only | Minor comment updates if "current behavior" language remains stale (no functional change). |
| `backend_nautilus/tests/test_paper_*.py` | Verify (no edit) | Existing assertions on native path + parity already cover; run under .venv-nautilus as gate. |

## Interfaces / Contracts

No new public interfaces. Internal:

```python
# LiveConfig (added)
execution_mode: str = "nautilus_trade_fill"   # "nautilus_trade_fill" | "compat_fixed_slippage"
live_mode: bool = True

# _build_actors_and_strategy (extended)
def _build_actors_and_strategy(
    ...,
    sim_config: Any,
    execution_mode: str = "nautilus_trade_fill",
    live_mode: bool = True,
    verbose: bool = False,
) -> tuple:
    ...
    strat_config = YAMLSignalStrategyConfig(
        ...,
        live_mode=live_mode,
        execution_mode=execution_mode,
    )
```

YAMLSignalStrategyConfig already declares the fields (no change).

LiveConfig construction for paper will carry the mode (testnet branch continues to construct its own for exec fields; can share base or pass-through).

## Testing Strategy

| Layer | What to Test | Approach |
|-------|-------------|----------|
| Unit | LiveConfig defaults + field presence | Instantiation + getattr in test (or just import smoke). |
| Integration | CLI paper start logs "execution_mode=nautilus_trade_fill"; _sim is None in strategy | Run under .venv-nautilus; inspect logs or debug print in _build; existing test_paper_smoke.py. |
| E2E / Gate | 1-day seeded paper run → live_capture → replay parity passes (count, dir seq, exit_reason seq, bar window ±1) | `test_paper_parity` (already exists per proposal); referenced in success criteria. No new test unless gap found on read. |
| Fidelity | Publisher/heartbeat read native equity when _sim=None | Covered by paper_smoke + native_exit_config_propagation + existing snapshot tests. |

Run: `python -m pytest backend_nautilus/tests/test_paper_smoke.py -q --tb=line` (under correct venv).

## Migration / Rollout

- No data migration. Paper `state_file` (logs/live_paper_state.json) format is `{capital, position, strategy}`; native `_save_state` populates the same keys from `_native_current_equity` (already implemented).
- Running paper session: stop via /stop (graceful, uses on_stop which handles both _sim and native close_all), then restart new binary. Old binary on revert will see state and default (pre-change) behavior.
- If stale state from old _sim-shaped run: best-effort load; position may reset on first native paper (document in release note / ADR).
- Routes always emit the native value for paper — no operator foot-gun via UI.
- Backtest default unchanged (compat remains regression bridge).

## Open Questions

- None blocking. The 4 business questions from proposal round are recorded in the proposal artifact; this design assumes answers confirmed "native is the only documented path for paper" and "replay-parity is the gate".
- Assumption validated by code read: native plumbing + guards + recorder already present; change is declaration + threading + cleanup.

**Design ready. Persisted to engram (see mem_save call).**
