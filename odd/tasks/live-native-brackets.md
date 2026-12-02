# Live native bracket exits (paper/testnet, flag OFF)

Make live paper/testnet manage SL/TP like the backtest default (ADR-0009): native reduce-only STOP_MARKET (LAST_PRICE) and LIMIT take-profits submitted on entry fill, instead of the bar-close market-exit heuristic. Branch `feat/live-native-brackets` from master `1672a13a`. Mainnet lane and its 5-gate chain stay untouched; default behavior unchanged.

## Specs

- S1 (owner, verbatim): "Si mi back tester va a tener resultados Diferentes a lo que voy a tener en operativa real, para qué me sirve bactestear si la operativa real va a ser algo completamente diferente."
- S2 (owner choice, verbatim): "Live con brackets nativos, flag OFF + testnet" — "Stops/TPs como órdenes reales en Binance, igual que el backtest; validación trade por trade en testnet (te pido autorización antes de cualquier sesión)."
- S3 Opt-in only: a live flag (not a `BacktestConfig` field) enables native brackets for `--paper` and `--testnet-exec`; any mainnet lane (`--real`/`--mainnet-exec`) refuses it fail-closed. Default OFF keeps today's live behavior byte-for-byte.
- S4 Fail-closed restart: bracket orders are not persisted, so with the flag ON a session must not arm on top of an existing position or open orders; it refuses with an actionable message.
- S5 Exits must stay possible after a kill-switch trip; flatten must not leave orphan protective orders.
- S6 Validation gate: testnet sessions only with explicit owner authorization per session; compare fills trade by trade against a Replay of the same captured tape (`scripts/compare_fills_vs_backtest.py`).

## Tasks

- [x] T1 [S3,S4,S5] Flag plumbing (CLI → LiveConfig → YAMLSignalStrategy), mainnet refusal, flat-start guard, flatten/kill-switch with brackets; tests first. Route: parent (after four bounded-worker stalls). Commits `a8177c0a` (S3) and the S4 latch commit.
- [ ] T2 [S3] Verification: gates, live/paper test suites, full suite, independent verifier, Judgment Day.
- [ ] T3 [S6] Testnet validation session(s) — blocked on owner authorization.

## Log

- L1 (owner, verbatim): "resolverías y cuál es tu recomendación para lo siguiente, y con mi aprobación te pones a trabajar según tu recomendación"
- L2 Audit (explorer, read-only): backtest path `yaml_signal_strategy.py:356–370` pins `_native_bracket_exits=False` when `live_mode`; brackets via `_submit_protective_orders` (`:2263–2420`), fill ledger `:2923–3265`; restart state `run_live_nautilus.py:1532–1731`, bracket orders not serialized (`:1434+`); kill-switch `live/execution_gate.py` allows exits; files to change are outside the Cribado hashed surface (do not add a `BacktestConfig` field).
- L3 Adapter capability (nautilus_trader 1.227.0, introspected): Binance Futures accepts LIMIT, MARKET, STOP_MARKET, STOP_LIMIT, MARKET_IF_TOUCHED, LIMIT_IF_TOUCHED, TRAILING_STOP_MARKET; STOP_MARKET with LAST_PRICE is sent as `workingType=CONTRACT_PRICE` through the algo-order endpoint, with reduceOnly — same trigger semantics as the backtest SL.
- L4 Worker route: four stalls (S4 policy question, blocked site-packages read, Lab-stop rule misread for an isolated worktree, broken test fixture); a fifth found that `YAMLSignalStrategyConfig` is built in the hashed `engine_runner.py`. Parent route avoids hashed files: the runner calls `YAMLSignalStrategy.enable_live_native_bracket_exits()` on the built strategy before `add_strategy`.
- L5 Evidence (parent-verified, nautilus_trader 1.227.0): `TradingNodeConfig()` defaults to `LiveExecEngineConfig(reconciliation=True)`; `NautilusKernel.start_async` awaits execution reconciliation and returns without starting the trader on failure, before `trader.start()` (strategy `on_start`).
- L6 S3: RED 8 failing → GREEN 9; related live/bracket/reconcile/gate/testnet/mainnet suites 706 passed, 6 skipped. S4 layer A (`_check_native_bracket_start_state` after `_instrument_id`, enforced by `_native_entry_blocked_at_start` before the ExecutionGate entry check; unknown cache state fails closed): RED 10 failing → GREEN 19. Layer B (persisted-snapshot refusal) not added: the snapshot is not venue truth and each lane's existing reconciliation already handles a stale persisted position; layer A reads the reconciled venue state. S5: no code change needed — `on_stop` and condition exits already cancel brackets when `_native_bracket_exits`, and `ExecutionGate.allow_exit` is untouched by the latch.
