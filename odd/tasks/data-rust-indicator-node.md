# Data Rust indicator node

Branch `feat/data-rust-indicator-node`, based on master `917ccf40`.
Separate Data indicator computation from capture while sharing the bot and Lab engine.

## Specs

- S1: Data's 3.0/3.1 indicators come from the same Nautilus actors and Rust IndicatorEngine (all 27 `RTB_NATIVE_ENGINE` slots) that Lab and bots use — owner: «para que data y lab utilicen el mismo motor rust».
- S2: A separate indicator-only Nautilus node, «sin estrategia ni órdenes», with live seeding like the bots; «Si se cae, no tira la captura».
- S3: TRADING UI, AI snapshot (`/api/analysis/snapshot`, Lab AI, Hermes/Public) and existing endpoints keep receiving the keys/shapes they consume today — «Data los sirve a TRADING, IA y Hermes con las mismas claves». List explicitly any key that cannot be produced identically; never silently drop or fake it.
- S4: «conservando captura y grabadores» — Binance capture, depth 3.2 products (DOM, Passive Levels, OB Changes, heatmap) and all recorders keep working unchanged.
- S5: After consumers are migrated and verified, remove legacy 3.0/3.1 indicator computation and the legacy signal engine from Data — «Después se retira 3.0/3.1 legacy y el motor de señales legacy».
- S6: If the node is down or stale, Data marks its indicators stale (no silent fallback to legacy values, no fabricated values); the freshness monitor reports it.
- S7: The node uses sim-time from exchange timestamps like the bots; no wall-clock in indicator output.

## Tasks

- T1 [S3] Key-contract inventory: every legacy key/shape consumed by TRADING, AI collector, signals and endpoints; mapping to Nautilus registry keys; gaps list; contract fixtures/tests — route: writer — commit: pending
- T2 [S1,S2,S7] Indicator-only node launcher (Nautilus live data client, no exec client, no strategy, 27 native slots, bot-equivalent seeding), publishing registry snapshots on loopback at the legacy 2 s cadence; tests — route: writer — commit: pending
- T3 [S3,S6] Data consumes node snapshots behind a source flag (legacy|node), stale marking, same WS/AI payloads; tests — route: writer — commit: pending
- T4 [S1,S3] Live shadow comparison legacy vs node key by key; documented differences and owner sign-off — route: writer — commit: —
- T5 [S2,S6] Supervisor manages the node process; freshness monitor checks it; runbook — route: writer — commit: —
- T6 [S5,S4] Switch default to node; remove legacy 3.0/3.1 modules and legacy signal engine from Data; depth/recorders untouched; tests — route: writer — commit: —
- T7 [S1–S6] Docs (CLAUDE.md, OPERATIONS_RUNBOOK, AI_MODULE, ORDER_FLOW_SNAPSHOT, DEPRECATION_BACKEND_OLD) — route: writer — commit: —

## Log

- L6 (T2 live smoke; T3 pending): Parent-provided evidence: four minutes on public Binance data; 932 keys, 27 native slots, binary 835274a4; OI and trades_1D seeded from data/. 273 values were None, mostly liq_* without forceOrder events; funding/net/technical families await warmup or streams. S7 caveat: the reused bot OI poller falls back to wall time when Binance omits a timestamp (scripts/run_live_nautilus.py:3915), inherited bot behavior, tracked but not changed. T3 implementation and verification remain pending.

- L5 (T2 in progress): Added indicator-node launcher, bot actor builder reuse with an empty unregistered host, public data-only config, loopback snapshots and focused tests. `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider backend_nautilus/tests/test_indicator_node.py -q`: 5 passed; `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider backend_nautilus/tests/test_live_actor_lookup.py -q`: 7 passed. No Binance connection; real TradingNode build and live operation remain unverified. Snapshot JSON preserves Python NaN/Infinity and converts tuples to arrays; unknown values fall back to repr.

- L4 (T1 key inventory): Nautilus snapshot 1,419 keys; non-depth consumer counts consumed/observed: UI components 645/627, UI signals 245/245, AI 244/229, legacy signals 72/71, REST 291/279. Consumer-scoped gaps: 17 consumer-dead (16 weekly plus vpoc_1h), 25 event-dependent, 4 non-registry, 0 missing. Key presence does not establish value/shape equivalence; T4 must verify. `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider backend_nautilus/tests/test_data_indicator_key_contract.py -q`: 6 passed (exit 0).

- L1 (owner request, 2026-12-07): «y leugo vamos con el tema de retirar los indicadores de legacy conservando captura y grabadores. para que data y lab utilicen el mismo motor rust....»
- L2 (owner decision via choice, 2026-12-07): selected «Proceso aparte: nodo Nautilus solo-indicadores (recomendado)» — «Un proceso igual al de un bot pero sin estrategia ni órdenes, con los 27 slots Rust, que le pasa los indicadores a Data. Data los sirve a TRADING, IA y Hermes con las mismas claves. Mismo código que los bots, así que lo que ves es lo que operan. Si se cae, no tira la captura. Después se retira 3.0/3.1 legacy y el motor de señales legacy.»
- L3 (read-only map, 2026-12-07, evidence at master 917ccf40): Data builds GeneralModule/OrderFlowModule/DepthModule in backend/main.py:1539-1574,1620-1628; IndicatorScheduler backend/utils/indicator_scheduler.py:357-382 (2 s cycle) feeds registry snapshots to ws_server indicator_update (backend/api/ws_server.py:291-299,533-543) and the TRADING store (frontend/src/hooks/useStore.ts:383-398; CVDTable, BarStatsTable, useSignalDetector); /api/analysis/snapshot + backend/ai_analysis/collector.py:18-29,214-279,371-410 (Lab AI via backend/lab_ai.py:48-52, Hermes/Public); a legacy SignalEngine runs in Data (backend/main.py:1575-1590; routes.py:105-117,1772-1784). Depth 3.2 (DOM/BookTracker, Passive Levels, OB Changes, heatmap) and recorders (DepthRecorder/HF use DOMProcessor; L2 raw; LiquidationRecorder) have no Rust equivalent among the 27 slots and stay. Data runs on system Python 3.14 via scripts/cooperative_backend.py (supervisor.py start --split); Lab on .venv-nautilus (Nautilus 1.231). No indicator-only Nautilus node exists today; live path is backend_nautilus/live + scripts/run_live_nautilus.py (TradingNode). AI collector adapts delta_dominance_{tf}→delta_direction_{tf} (collector.py:260-268).
