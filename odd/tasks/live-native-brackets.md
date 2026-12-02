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

- [ ] T1 [S3,S4,S5] Flag plumbing (CLI → LiveConfig → YAMLSignalStrategy), mainnet refusal, flat-start guard, flatten/kill-switch with brackets; tests first. Route: parent.
- [ ] T2 [S3] Verification: gates, live/paper test suites, full suite, independent verifier, Judgment Day.
- [ ] T3 [S6] Testnet validation session(s) — blocked on owner authorization.

## Log

- L1 (owner, verbatim): "resolverías y cuál es tu recomendación para lo siguiente, y con mi aprobación te pones a trabajar según tu recomendación"
- L2 Audit (explorer, read-only): backtest path `yaml_signal_strategy.py:356–370` pins `_native_bracket_exits=False` when `live_mode`; brackets via `_submit_protective_orders` (`:2263–2420`), fill ledger `:2923–3265`; restart state `run_live_nautilus.py:1532–1731`, bracket orders not serialized (`:1434+`); kill-switch `live/execution_gate.py` allows exits; files to change are outside the Cribado hashed surface (do not add a `BacktestConfig` field).
- L3 Adapter capability (nautilus_trader 1.227.0, introspected): Binance Futures accepts LIMIT, MARKET, STOP_MARKET, STOP_LIMIT, MARKET_IF_TOUCHED, LIMIT_IF_TOUCHED, TRAILING_STOP_MARKET; STOP_MARKET with LAST_PRICE is sent as `workingType=CONTRACT_PRICE` through the algo-order endpoint, with reduceOnly — same trigger semantics as the backtest SL.
