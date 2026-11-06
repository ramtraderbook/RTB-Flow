# Depth strategy Replay — synthetic end-to-end proof
Execute the real YAML strategy with the existing passive/pay actors, signals and native fills.
Base:8644049324c28629893dccf35e4732c68c92a615. Test/documentation only; no publication or live activation.

## Specs
- S1 — User authorization verbatim: "dale continua".
- S2 — Accepted proposal verbatim: "Falta comprobar esta cadena completa:" / "Datos sintéticos → indicadores → estrategia YAML → señal → orden → fill, incluyendo que los gaps impidan señales con datos inválidos."
- S3 — Accepted scope verbatim: "Ese es mi próximo bloque recomendado: demostrar que lo migrado funciona dentro de una estrategia ejecutada, manteniendo SCREENING-only, sin activar live ni certificar rentabilidad."

## Tasks
- T1 | S1-S3 | done | route:inline; real strategy/actor/venue positive fixture for passive and pay | commit:pending
- T2 | S1-S3 | done | route:inline; gaps/no-data, seed and recovery on the same harness | commit:pending
- T3 | S1-S3 | in_progress | route:inline; selected regression checks, scope documentation and normal local commit | commit:pending

## Implementation boundaries
- Allowed source edits: backend_nautilus/tests/test_depth_strategy_replay_e2e.py; docs/NAUTILUS_RAW_DEPTH_REPLAY.md; this tracker. Excluded helper/evidence artifacts may use tmp/depth-strategy-replay-e2e/.
- No production code, shared helpers, hashed cache surfaces, schema/config changes, installs, build, live sessions, network/data acquisition, cache rebuild, merge or push. A discovered production defect is reported before expanding this test-only scope.
- One dependent test unit, inline. Existing .venv-nautilus interpreter only. Existing authorized S4/pay synthetic-state subtree via tmp/depth-passive-pay/run_checks.py with new unique labels,25s inner timeout/no automatic retry of timeouts/setup failures. No repository/dependency/data copies.
- Use the real YAML loader, dependency planner, actor/strategy factory, BacktestEngine, production fill flags, actual raw snapshots/trades/bars. No fake signal, evaluator, registry publisher, entry bootstrap or fill handlers. Minimal OHLCV+depth plan and naturally cold-start RANGE context must be disclosed, not sold as full-context coverage.
- Check both new indicator families; positive native entry and terminal exit; gaps before evaluation and first reseed cannot signal/submit/fill, later valid recovery can. Public signals, orders/events, positions and exported trade rows are the oracles, not strategy private state.
- Tests-only evidence improvement, not requested behavior change: no artificial RED. If initial assertions fail, classify fixture/setup versus actual behavior failure honestly and preserve each run.
- Risk assessment concerns this diff (tests/docs), not all underlying trading code. Independent verification of prior production changes remains separate. Do not retry the old incompatible worker/full-copy verifier.

## Log
- L1 — User request verbatim: "dale continua".
- L2 — Read-only explorer mw5a26e4-1e-p61d returned map; parent spot-check found the suggested golden-fill reference overrides entry bootstrapping, so it cannot prove the requested chain. Only venue/cache patterns are reused, not that probe. Existing raw-depth native-delivery test still deliberately excludes strategy execution. MarketModeClassifier naturally starts RANGE; real ContextEvaluator grants configured modes without injecting synthetic context or disabling its macro gate.
- L3 — Initial strategy-e2e-positive run executed normally but2test assertions failed because the synthetic YAML used tp1_close_pct=0 (rejected by the real validator). This is an invalid fixture, NOT behavioralRED, production defect, unavailable runner or timeout. Preserve evidence in S4/pay/evidence/strategy-e2e-positive.*. Corrected fixture to supported100% terminalTP1 with no TP2; expected exit reason is derived from that configuration, not adjusted to observed fills.
- L4 — T1 positive chain observed: strategy-e2e-valid-yaml2PASS/6knownwarnings/1.22s, exit0. Both real actors drive unmodified YAMLSignalStrategy; public OrderFilled events confirm0.01BTC BUY50000→SELL50500, terminalTP1,3orders,flat/no-orphan state before and after engine.end. Macro gate remains enabled; natural RANGE fallback. No production code changes or fake registry/evaluation/entry handlers. T2 begins on the same fixture.
- L5 — T2 observed6PASS/14knownwarnings/1.47s in strategy-e2e-gaps, exit0. Both actors: pre-gap indicatorTrue, gap/no_data before evaluation -> no signal/order/position/fill and unchanged1000USDT; firstseed also blocks; valid recovery within1h on same day can open/close exactly once (proves rejected evaluations did not consume cooldown/daily allowance). Public output only, macro gate active, OHLCVclose available. No production defect/fix, no artificialRED; T3 selected regression/docs begins.
- L6 — T3 selected regression strategy-e2e-regression:509PASS/20known NumPy/pandas warnings/8.70s, exit0 (6new cases + previous22targets/503tests, including backend determinism). Existing pytest-asyncio notice retained. ASSESS:medium,3paths/308lines, RDDoff/reviewDuefalse, self-verification only/no independent verifier required (no Task Size high-risk diff). Structural check: exactly test+doc+tracker, code_hash6f84ecab57adda09 unchanged; no production/shared-helper edits, so differential not applicable. Full suite/build/live/calibrated fills/PnL/promotion not run or claimed. Risk:none for this test/doc-only change. Checks complete; normal local source/receipt commits remain.
