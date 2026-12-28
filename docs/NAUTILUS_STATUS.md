# Nautilus — Estado, Roadmap y Fidelity Gates

> **Doc vivo y única fuente de verdad** sobre el estado de la migración a NautilusTrader, el roadmap por fases y los fidelity gates.
> Reemplaza y consolida a los antiguos `NAUTILUS_COMPLETION_PLAN.md`, `NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` y `FIDELITY_GATES_STATUS.md` (fusionados acá el 2026-06-21 para eliminar las tres matrices de estado que driftaban entre sí).
>
> **Para operar** (CLI/API/UI, cache modes, benchmark de screening): `docs/NAUTILUS_BACKTESTER_USAGE.md`.
> **Ladder de promoción** (backtest → screening → paper → testnet → real): `docs/STRATEGY_PROMOTION_WORKFLOW.md`.
> **Contexto histórico de la migración**: `docs/archive/MIGRACION_NAUTILUS.md`.

---

## 1. Respuesta corta

### Speed and live parity — 2026-12-02

The Rust ports and final pilot results are summarized in [program closure](research/RUST_VP_AND_CACHE_SPEED_2026_12.md). The Rust engine merged in #318–#323; Lab defaults to all 27 Rust slots since #324. The rebuilt Cribado cache (#325) has `code_hash=c8a6bfa8ef1f62c8` and covers 299 days, 2026-01-01 through 2026-10-26.

- #308 adds opt-in `--native-brackets` for paper/testnet: native exchange SL/TP like backtest, default OFF; mainnet accepts it only with `MAINNET_NATIVE_PROTECTION_ENABLED=true` (false by default, fail-closed). #311 requires Campaign Replay and WFO to pass both native and `--legacy-bar-exits`; the dual pair adds no search-cost trials. Pre-existing Cribado/Replay double counting remains tracked.
- T4 (live event trading): `evaluation.mode: interval`/`on_change` and taker LIMIT `limit_fok`/`limit_ioc` run in paper (and simulated `--testnet`) with automatic native brackets, real quote stream subscription for intrabar live (bar_close subscriptions unchanged), event-time cadence, freshness/warm-up gates, deferred execution-gate re-check, live-adapted S24-S37 (including immediate market close on a stop rejected as already triggerable when a processed trade passed it), and session/API metadata (`evaluation_mode`, `evaluation_interval_seconds`, `entry_order`, `entries_killed`) plus per-entry decision/submit/fill time and price. Supervised testnet real order submission (`--testnet-exec`) accepts these modes/orders with native brackets (automatic for intrabar; refused without native brackets before any network or node work in CLI/API/supervisor); the supervised testnet sessions passed on 2026-12-25, and unattended use is not recommended until T17 of `odd/tasks/event-trading-live.md` is verified. Mainnet shares the testnet protection builder (T4/S9) and accepts these modes/orders/native brackets only with MAINNET_NATIVE_PROTECTION_ENABLED=true (false by default, fail-closed; the same five gates remain; depth stays refused; HTTP and supervisor never set it nor arm mainnet). `bar_close` on `--testnet-exec`, live behavior and subscriptions are unchanged. Still uncovered: multi-slice growth of a partial IOC after its stop was already accepted (conservative sizing on first fill/while pending) and empirical testnet order-by-order validation remains owner-run.
- T5 (S7 paper L2 depth): `evaluation.mode: interval`/`on_change` paper accepts all twelve Module 3.2 depth actors behind `--allow-screening-depth-live` (SCREENING-only, non-promotable). The gate rejects before network/node without the flag; testnet/mainnet reject the eleven non-Layering actors even with the flag; existing Layering behavior outside paper and bar-close paths are unchanged. One public live book feeds raw actors at 100 ms and recorder-identical `$100` bucketed actors at 1 s (shared extractions, top-20 range/order, mark price) with all actors before the strategy on the owner loop. Gaps/reseed/disconnect/stale/REST failure hold/clear keys, block entries, keep open-position protection/exits and recover on a valid book; newest-book coalescing reports skipped counts and holds decisions on lag/superseded books in `depth_feed` snapshot/API. Load measured offline on 2,000 levels/side stays ~2–22 ms median per raw snapshot (max ~30 ms); S9 recording is already covered by Data `DepthL2RawRecorder` + `DepthHFRecorder`, no second heavy recorder added.
- T5k (S17): real testnet order submission (`--testnet-exec`, all argparse abbreviations and supervisor paths) is closed for `interval`/`on_change` and `limit_fok`/`limit_ioc` without native brackets before network/node creation; T18 opened supervised testnet with native brackets (automatic for intrabar). The supervised testnet sessions passed on 2026-12-25; unattended use is not recommended until T17 of `odd/tasks/event-trading-live.md` is verified. Paper and simulated `--testnet` still run them and `bar_close` on testnet-exec is unchanged. Mainnet now shares the protection builder (T4/S9) and accepts these modes/orders/native brackets only with `MAINNET_NATIVE_PROTECTION_ENABLED=true`; the same five gates remain and depth stays refused. Protection faults are bounded in `owner.faults`, counted per session with the last fault in snapshot/API (`protection_faults`, `protection_fault_count`, `protection_fault_last`), log once per position, and `_service_corrective`/`_last_price_fallback` use the same guard. Docs: `NAUTILUS_BACKTESTER_USAGE.md`.
- #309 adds testnet market data support (TRADING_HALT shim and BTCUSDT precheck, exit 2), real USDT equity, cache-based venue position reads and snapshot signature retry. #312 loads the traded instrument in execution clients so fills carry real commission and trade_id, and records every partial fill. #313 retains live Footprint trades arriving before their bar; backtest remains byte-identical to master. #310 makes approval rejection free of SQLite side effects.
- First real native-bracket testnet trade, session `diag-forced110-902a3ea7-05`: entry 0.0018 BTC at 59,703; native STOP_MARKET SL filled at 59,669.9 in two partials, TPs expired, price loss −0.06 USDT.
- Bit-exact backtest/live equality is not achievable given latency and real tick order; the goal is the same exit model with a measured, bounded residual. Still pending: one authorized 0.002 BTC testnet session (valid on both testnet's 0.0001 and backtest's 0.001 step) and trade-by-trade Replay comparison of its captured tape. A fill update lacking commission fields still records zero (ledger change deferred); FlowEma DeltaSnapshot subscription is routed to the venue client in live; backtest discards a trade after an empty period (pre-existing, ~0 on mainnet).


### L2 experimental: respuesta operativa

`nautilus_l2_fill` está implementado **solo para backtest-only sensitivity-only** mediante el replay explícito y autoridad-bound de L2. Siempre resulta `EXPERIMENTAL`, es **non-promotable** y su autoridad exige `self_approved=false`; no habilita paper, testnet, live ni mainnet. El **bucketed depth actor tier** y el carril L2 son independientes: queda pendiente la **calibrated book/queue/fill fidelity** y **neither grants promotion**. La captura de mercado prueba que se usaron inputs capturados, **does NOT imply queue/FIFO fidelity**, paper/live parity, edge, PnL certification, or mainnet readiness. El modelo conserva dos motores: **Motor Legacy** (`backend/`) y **Motor Nautilus** (`backend_nautilus/`, canónico); L2 no cambia sus carriles existentes.

NautilusTrader es el **motor canónico** de RTB-Flow para backtest, paper y futura ejecución real (`backend_nautilus/`). La ejecución económica ya es **nativa por default**: `nautilus_trade_fill` envía órdenes Nautilus y los fills/PnL salen del `SimulatedExchange` y del event ledger de Nautilus. El `TradeSimulator` (`compat_fixed_slippage`) quedó como **bridge de regresión legacy/baseline**, no es la ejecución final.

Lo que falta para "migration complete": la validación empírica de capital real con evidencia sostenida de testnet (B5 — el carril de ejecución YA está construido y gateado OFF por defecto, ver §4.3), la calibrated book/queue/fill fidelity posterior al ship del carril L2, y consolidar performance de screening masivo. El **Módulo 3.2 Depth está portado PARCIALMENTE**: DOM + WALLS + STACKING + EXHAUSTION y el piloto `LayeringActor` sobre `RawL2Snapshot` corren como actores Nautilus (trust tier SCREENING-only; requieren fresh Replay Nautilus porque Cribado no tiene feed depth; nunca promovidos a VALIDATED/paper/real; el carril P1.3 existente tampoco los promueve). Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement también están registrados para fresh Replay Nautilus: 9/8/7/12/5/7 claves explícitas, cobertura `partial`, SCREENING-only y no promoción. Live los rechaza con exit 2 incluso con el override exclusivo de Layering. Refreshing agrega 3 claves raw SCREENING y observación privada por callbacks, sin launcher ni ejecución live; la validación real y lthttf_* siguen pendientes. Ver [alcance refreshing](NAUTILUS_REFRESHING_INTEGRATION.md) y [alcance verificado](NAUTILUS_RAW_DEPTH_REPLAY.md).

## 2. Por qué Nautilus (y no reescribir ni hftbacktest)

| Criterio | NautilusTrader | hftbacktest |
|----------|----------------|-------------|
| Rol | **Backbone** — kernel, matching engine, replay, live trading | **Referencia futura** para modelado L2/queue |
| Kernel | Rust + bindings Python, single-thread determinístico | Rust, event-driven, queue-position |
| Paridad backtest/live | Mismo kernel, mismos adapters, mismo código de estrategia | Solo backtest; sin path de live |
| Madurez | 7+ años, uso institucional | Más joven, research |
| Fill model | Matching engine L1/L2/L3, latencia configurable | Queue-position-aware (superior para HFT) |
| Decisión | **Adoptar como motor canónico** | **Estudiar su fill model en Phase 5** |

Decisión firme: continuar con Nautilus como backbone, **NO reescribir desde cero** (se desperdiciaría el port de los 27 actores canónicos 3.0/3.1/3.3 + hasta 12 actores depth 3.2 SCREENING). El carril EXPERIMENTAL de sensibilidad vinculado a autoridad está shippeado; Phase 5 solo sigue la fidelidad calibrada de queue/book/fill, no como reemplazo.

---

## 3. Arquitectura de dos carriles (Cribado vs Validación)

```text
┌──────────────────────────── CARRIL A: CRIBADO (SCREENING) ────────────────────────────┐
│  aggTrades → Nautilus BacktestEngine (full actor plan)                                 │
│    → snapshot de bar/indicadores en los boundaries de la estrategia                    │
│    → DayCache/RangeCache canónico (strict key)                                         │
│    → evaluador batch de YAMLs sobre snapshots                                          │
│    → label: SCREENING  ·  Uso: filtrar candidatos  ·  Confianza: SOLO señales          │
└────────────────────────────────────────────────────────────────────────────────────────┘
┌──────────────────────────── CARRIL B: VALIDACIÓN (FIDELITY) ──────────────────────────┐
│  aggTrades → Nautilus BacktestEngine (full/parity actor plan)                          │
│    → YAMLSignalStrategy → submit_order() → SimulatedExchange                           │
│    → eventos OrderFilled / PositionOpened / PositionClosed                             │
│    → métricas del event ledger de Nautilus                                             │
│    → label: VALIDATED  ·  Uso: finalistas  ·  Confianza: execution-grade = la verdad   │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

**Regla:** los resultados del cache son SCREENING hasta que el Carril B los promueve. **Nunca** confiar el cache como prueba final de edge. (Equivale a los modos "Cribado" y "Replay Nautilus" de la terminología canónica de `CLAUDE.md`.)

---

## 4. Matriz de estado (verdad actual)

| Componente | Estado | Notas |
|------------|--------|-------|
| BacktestEngine / streaming | ✅ DONE | Kernel, clock y dispatch de Nautilus |
| 27 actores canónicos (3.0/3.1/3.3) | ✅ DONE | Paridad byte-exact; incluye Liquidation/Funding/NetPositions; `TechnicalIndicatorsActor` = 150 keys en 5 TFs. Incluye `ChangepointActor` (Módulo 3.1, SCREENING-tier) y `FlowConfluenceActor` (el 27.º, Módulo 3.1, agregado por p3-flow-context-score) — ambos parte del plan canónico (`FULL_ACTOR_ORDER`). |
| Actores 3.2 Depth (DOM/WALLS/STACKING/EXHAUSTION) | ✅ DONE (SCREENING-only) | Hasta 4 actores depth (bucketed $100) se agregan cuando la estrategia los referencia. **Trust tier SCREENING-only, con fresh Replay Nautilus**; Cribado los rechaza sin feed depth — nunca VALIDATED/paper/real; el carril L2 existente tampoco concede promoción. Los siete actores raw-L2 (Layering y los seis nuevos) se listan abajo; ninguno cambia estos cuatro actores bucketed ni el fallback canónico. |
| Feed L2 crudo para indicadores (`RawL2Snapshot`) | ✅ DONE (Paso 1 del design spike) | Book por-precio (no bucketed) hacia actores Nautilus vía `on_data`; loader chunked por-día en backtest + reconstrucción incremental en live desde `@depth@100ms`. Pieza compartida que desbloquea el resto de la deuda 3.2 sub-bucket. **NO es el carril L2 de ejecución** — no toca el matching engine ni `SimulatedExchange`; ambos carriles permanecen separados y ninguno habilita promoción. Ver `docs/NAUTILUS_L2_DEPTH_FEED_DESIGN_SPIKE.md`. |
| `LayeringActor` (Módulo 3.2, sub-bucket) | ✅ DONE (SCREENING-only, piloto) | Primer detector re-autorado sobre el feed raw-L2 (11 keys, sim-time, simétrico bid/ask). SCREENING-only, igual régimen que DOM/WALLS/STACKING/EXHAUSTION. Conserva su override live explícito; el dispatcher ahora entrega en el loop propietario. No concede promoción ni demuestra arranque nativo/paridad live. |
| Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement | ✅ REGISTRADOS (Replay SCREENING-only) | 48 claves explícitas (9/8/7/12/5/7), cobertura `partial`, nunca `ready` ni promovible. Fresh Replay con raw L2; Pulling/Spoofing/PassiveAbsorption/PayMovement también consumen trades; SAT conserva su productor y semántica de stacking. Cribado y activación live rechazados; override de Layering no aplica. `lthttf_*` sigue sin soporte. Prueba nativa sintética de entrega, no ejecución de estrategia YAML/PnL. Ver `docs/NAUTILUS_RAW_DEPTH_REPLAY.md`. |
| `YAMLSignalStrategy` dentro de Nautilus | ✅ DONE | Evalúa señales y emite órdenes Nautilus |
| Ejecución `nautilus_trade_fill` (NATIVA) | ✅ DONE (default, canónico) | Fills/PnL del `SimulatedExchange` + event ledger; parity CI gate activo (B1 promovido 2026-06-11) |
| Ejecución `compat_fixed_slippage` | ✅ DONE (bridge legacy) | `TradeSimulator`; determinístico, parity-tested; solo regresión/baseline |
| Exits intrabar nativos (ADR-0009) | ✅ DONE — **default en BACKTEST** | Cierra la deuda de "exits no-tick": SL/TP1/TP2 nativos reduce-only (OCO/cancel, partial, condition exits, trailing via `modify`) llenan **intrabar por orden de tick** en vez de la heurística `low→high→close` a cierre de vela 5m. Determinístico ×3; 2 reviews adversariales. `native_bracket_exits` es **default `True`** en backtest (ADR-0009, PR #138) — escape hatch `--legacy-bar-exits` (o `native_bracket_exits=False`) para volver a la heurística vieja. **Atribución del ledger:** cuando un leg **terminal** de qty completa hace partial-fill en slices finos y un SL hermano cierra el resto, el ledger SEPARA en dos filas atribuidas (la porción `is_partial` del leg terminal — `take_profit_1` o `take_profit_2` — + el remanente `stop_loss`), no una fila fusionada mal etiquetada. Ahora cubre **TP1 y TP2** (TP2 siempre cierra 100% del remanente); condition exits mantienen su fila única. El dinero siempre conserva (los deltas por-leg suman `Position.realized_pnl`); solo se recupera la atribución por-razón. Native cobra maker/taker por fill real, así que `total_fees` diverge de `compat_fixed_slippage` **by-design** (el test full-day de paridad valida `trade_count`+`win_rate` y trata la divergencia de fees como warning intencional). **LIVE sigue pineado a legacy** (`native_bracket_exits=False`) hasta que el owner valide en paper que los fills bracket replican los fills reales dentro de tolerancia (Default B). Cero impacto en Cribado. Ver `docs/ADR/ADR-0009-native-intrabar-bracket-exits.md` y `openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/` |
| Ejecución `nautilus_l2_fill` (L2/depth) | ✅ EXPERIMENTAL (backtest-only) | Replay con autoridad, snapshot y segmentos L2; sensitivity-only, non-promotable, `self_approved=false`. Gap CLEAR/reseed y motor fresco por segmento; no prueba FIFO, paper/live parity, edge, PnL ni mainnet. |
| Fidelity gates (determinism, wall-clock, clasificación) | ✅ DONE | Ver §6 |
| Actor dependency planner | ✅ PROMOTED (guarded) | Default para VALIDATED (`--planner-mode warn`); fallback al full plan de 27 actores canónicos para WARNING/`compat`; paridad byte-exact probada |
| Cache Nautilus-native (Cribado) | ✅ DONE | Strict key/path (`backend_nautilus/backtest/cache.py`); CLI `build_cache_nautilus.py` + UI CachePanel; validación final = fresh replay |
| Claridad de cache mode API/UI | ✅ DONE | `cache_mode = none \| nautilus_native` en API Nautilus; bridge `legacy` **eliminado** (HTTP 400) |
| Generator → Cribado Nautilus (default) | ✅ DONE (B3 + SDD-3, `ed2ed5b`) | `use_nautilus=True` default en AUTO/MANUAL/LLM; pre-flight coverage; depth gate; `liq_*` ported; SCREENING→VALIDATED UI + production gate |
| Mass batch evaluator (Capa 3) | ✅ DONE (B3 PR1–4) | `nautilus_batch_worker`; **PR4 (paralelo masivo) YA NO está deferido** — `backend_nautilus/backtest/nautilus_cache_parallel.py::batch_evaluate_parallel` particiona por ESTRATEGIA (nunca por día/snapshot), cada worker corre el evaluador serial sin tocar, y la reensambla respeta el orden original de `strategy_names`. Gate bit-exacto activo: `test_cribado_batch_parallel_equivalence.py` (serial ≡ paralelo, workers 2 y 3) + prueba directa de la premisa read-only ADR-5. El cache se lee **streameado día a día** (ver fila siguiente), así que el pico de memoria por worker ya no escala con el rango. |
| Cache range streaming (`load_range_strict`) | ✅ DONE | Preflight EAGER de todo lo decidible desde el payload crudo (presencia, staleness de key, `schema_version`, `source`, estructura del payload de snapshots), después **yield de un día validado por vez, siempre en orden cronológico** (el sort vive en la librería, no en el call site — el estado cross-day depende de eso). Cierra el `MemoryError` de rangos largos (176 días ≈ 3,4 GB materializados de una) y su no-determinismo bajo presión de RAM: retención O(rango) → O(1), en régimen ~2 días vivos (la variable del loop sostiene el día N mientras se decodifica el N+1). Reproducible con `python scripts/measure_cache_range_memory.py`; corrida de referencia sobre 40 días sintéticos: pico **534,8 MB → 30,4 MB** (17,6×), mismos snapshots visitados. **Caveat honesto:** dos gates que necesitan el `DayCache` reconstruido (orden/cantidad de snapshots y dead-day) ahora saltan mid-stream, no antes de evaluar — fail-closed, ya no fail-fast; subirlos al preflight costaría decodificar cada día dos veces. Contrato fijado por `backend_nautilus/tests/test_cache_range_streaming.py`. |
| Paper/live same-path gate (Phase 4) | ✅ DONE (2026-06-12) | Paper usa `nautilus_trade_fill`; `test_paper_parity` + `LiveTradeRecorder` es el gate estructural |
| Testnet automation (B4) | ✅ DONE | Checklist/gate automatizado de smoke testnet |
| Capital real — lane (Paso 8, `paso8-real-execution-cockpit`) | ✅ BUILT, gated OFF | `--real`/`--mainnet-exec` en `run_live_nautilus.py`; default `MAINNET_EXEC_ENABLED=false` + `MAINNET_EXEC_DRY_RUN=true` → cero órdenes. `assert_mainnet_safe` bloquea el build de `TradingNode` salvo 3 gates simultáneos (env=LIVE, `MAINNET_EXEC_ENABLED=true`, evidencia válida) + gate 4 (`--confirm-mainnet` == `MAINNET_CONFIRM_TOKEN`). HTTP (`/start`) NUNCA puede armar mainnet (solo `mode: paper\|testnet`, 400 en cualquier otro valor). Ver §4.3 |
| Capital real (B5) — validación empírica | ⛔ BLOCKED | El lane existe pero NO está validado: falta evidencia de PnL sostenido de sesiones testnet reales (con prueba de venue) derivada a `logs/mainnet_evidence.json` y arming manual deliberado del operador |
| Benchmark targets de performance | ⏳ PENDING | El playbook documenta comandos/metadata, no objetivos de velocidad |
| Módulo 3.2 Depth en Nautilus | 🟡 PARCIAL (SCREENING) | DOM/WALLS/STACKING/EXHAUSTION (bucketed) + LAYERING (feed L2 crudo, piloto) portados como actores (SCREENING-only; requieren fresh Replay Nautilus, no Cribado). Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement también portados para Replay SCREENING, con rechazo live incondicional. Refreshing agrega Replay y API privada de observación; no prueba adquisición/paridad real ni permite ejecución live. lthttf_* sigue pendiente. El carril actual nunca promueve; cualquier promoción futura requiere evidencia empírica separada y una decisión explícita del owner; los actores depth permanecen SCREENING-only. |
| Liquidation halt (maintenance-margin) | ✅ DONE (v1, native lane only) | `_check_liquidation` en `YAMLSignalStrategy.on_bar` (5m), AFTER el exit loop SL/TP/condition — **bar-close conservador**, NO una reescritura intrabar del `SimulatedExchange` (fast-follow diferido). Fuerza el close al precio de liquidación cross-margin (`backend_nautilus/backtest/margin_tiers.py`, tabla MMR versionada BTCUSDT USDT-M en `backend_nautilus/backtest/data/`) cuando la posición sigue abierta tras el exit loop y el peor precio del bar cruzó `liq`. Métrica evento-based `liquidation_halts` (NO reusa el flag de depleción `liquidated`); `breach_but_escaped` disclosa los casos residuales (TP-escape, dip de la vela de entrada) que el modelo bar-close no resuelve. Solo carril `nautilus_trade_fill`; compat (`TradeSimulator`) sin halt (fast-follow separado). Flag `--no-liquidation-halt` (rollback/debug). Ver `openspec/changes/archive/2026-07-12-nautilus-liquidation-halt/design.md` y `docs/NAUTILUS_BACKTESTER_USAGE.md`. **PENDIENTE**: verificar la tabla MMR seed contra el schedule LIVE de Binance antes de confiar resultados con leverage alto/posiciones grandes. |
| Funding settlement (perps) | ✅ DONE (v1, native lane only) | `_accrue_funding` en `YAMLSignalStrategy.on_bar` (5m), AFTER el exit loop, BEFORE `_check_liquidation` — modela el settlement REAL de funding de Binance USDT-M (00:00/08:00/16:00 UTC) cuando el grid de 8h cruza dentro de un bar. Acredita `accrued_funding` (signed) sobre quien tenga la posición al instante de settlement (discriminador estructural: open trade / stash `_native_ledger_trade_pending_close` / stamp intrabar — nunca reason strings), usando `bar.close` como proxy de mark-price y la cantidad LIVE (`remaining_quantity`, nunca `entry_quantity` durante un TP1 diferido). Fold a `pnl_net`/equity SOLO al close terminal (normal, liquidación, o EOD-open vía `unscored_open_funding` en `reconcile_three_way`) — nunca muta equity mid-hold. `pnl_gross` se mantiene price-only (funding neteado de vuelta); `total_funding` cruza contra el contador de estrategia `funding_total`. Tabla `data/btcusdt/funding_rate/funding_rates.json` (gitignored, `scripts/download_funding_history.py --from 2025-01-01`, fetch owner-run); sin tabla → fail-soft INFO, `funding_modeled: false` (nunca CRITICAL — estado esperado en clone fresco). Cobertura tri-state (`funding_coverage`: full/partial/none) con banner ruidoso si >5% de ventanas faltan. Solo carril `nautilus_trade_fill`; compat (`TradeSimulator`) y live/paper/testnet/real SIN modelar (el venue real cobra funding directamente ahí). Flag `--no-funding-settlement` (rollback/debug). `funding_settlement_enabled` blacklisteado en `cache.py` — NO fuerza rebuild del Cribado. Ver `openspec/changes/archive/2026-07-12-nautilus-funding-settlement/design.md` y `docs/NAUTILUS_BACKTESTER_USAGE.md`. **MEDIDO**: diagnóstico offline sobre 117/117 settlements, 2026-07-25..2026-09-01; error absoluto máximo 0,00205949 USDT/BTC/cobro contra mark real, no PnL de posiciones ni cota universal. Modelo económico intacto; procedencia en `docs/FUNDING_PROXY_AUDIT.md`. **PENDIENTE**: decidir si `funding_total` va al reporte de promoción de estrategias. |

---

## 4.1 Escalera de fidelidad de ejecución (cuándo usar cada modo)

Nautilus es un motor de fidelidad **configurable**: soporta varios niveles de simulación de fills y vos elegís según la estrategia y la data. RTB-Flow lo expone como `--execution-mode`. **Regla de oro: usá la fidelidad que tu estrategia necesita, no más.**

| Escalón | Modo | Qué hace | Cuándo usarlo |
|---------|------|----------|---------------|
| 1 · baseline | `compat_fixed_slippage` | Fills con slippage fijo (`TradeSimulator`). Determinístico, barato. | Solo regresión/baseline. **Nunca** para decidir edge. |
| 2 · default ✅ | `nautilus_trade_fill` | Fills nativos del `SimulatedExchange` a nivel trade/vela + event ledger real. | **La mayoría de las estrategias.** Fiel para todo lo que no pelee la punta del libro (swing, intradía, targets razonables en BTC líquido). |
| 3 · L2 ✅ EXPERIMENTAL | `nautilus_l2_fill` (≡ "P1.3") | Replay L2 explícito de **sensibilidad**, backtest-only; consume niveles, parciales y slippage del libro bajo autoridad. Es non-promotable y no prueba paper/live parity. | **Solo microestructura experimental**: análisis de sensibilidad para spread/tamaño/depth; no valida edge ni habilita paper, testnet, live o real. |

**Nautilus YA trae la maquinaria del escalón 3** (`SimulatedExchange` + `BookType.L2_MBP` + `OrderBookDepth10`/`OrderBookDelta`). Por eso "P1.3" **no es construir un motor de fills** — es *enchufar* nuestra data L2 al motor que ya existe y **validarlo**.

## 4.2 Seguimiento posterior al ship de `nautilus_l2_fill` (P1.3)

> **No confundir con el feed de indicadores.** El feed L2 crudo para INDICADORES (`RawL2Snapshot`, Paso 1 de `docs/NAUTILUS_L2_DEPTH_FEED_DESIGN_SPIKE.md`) YA está shippeado y alimenta actores como `LayeringActor` vía `on_data` — es una pieza separada y más liviana que NO toca el matching engine. `nautilus_l2_fill`/P1.3 (FILLS book-aware contra `SimulatedExchange`) está shippeado como sensibilidad EXPERIMENTAL; las razones de abajo describen solo la calibración que sigue pendiente.

El rationale de diferimiento en Engram es histórico/superseded; el seguimiento vigente es calibrar fidelidad sin cambiar la clasificación EXPERIMENTAL ni la prohibición de promoción.

**Seguimiento vigente — carriles separados, sin gate de promoción:** `nautilus_l2_fill` ya está shippeado como sensibilidad EXPERIMENTAL y no cambia el estado SCREENING-only de los actores depth. La calibración pendiente no reabre su implementación ni convierte sus resultados en evidencia para VALIDATED, paper, testnet o real.

El feed raw-L2 y `LayeringActor` continúan como actores de SCREENING; su existencia y el carril de sensibilidad no satisfacen por sí solos la cobertura, calibración ni evidencia externa necesarias para fidelidad adicional.

**Seguimiento — CUÁNDO calibrar fidelidad adicional** (los tres a la vez):

1. walls/stacking (u otro depth) produce una estrategia que screening confirma con **edge**, Y
2. el recorder tiene **semanas de data L2 cruda** acumulada, Y
3. estás **quemando demasiado tiempo en paper** validando finalistas de depth.

Hasta entonces, el carril sigue siendo evidencia de sensibilidad EXPERIMENTAL; paper/testnet y datos externos siguen siendo necesarios para calibrar la fidelidad de fills, sin promoción automática.

**Techo conocido:** la parte de *queue-position* de P1.3 es **imposible** en el stream público de Binance (no expone order IDs). Aun un P1.3 "completo" daría fills book-aware pero **no** posición-en-fila real.

---

## 4.3 Mainnet execution lane — construido, apagado por diseño (Paso 8)

**Guía del operador:** [`docs/REAL_OPERATION_GUIDE.md`](REAL_OPERATION_GUIDE.md)
(español: antes de armar, arming en dry run y real, alertas, parada/desarme,
rechazos y límites). Este §4.3 es la fuente del detalle técnico.

`openspec/changes/archive/2026-07-07-paso8-real-execution-cockpit/` construyó el carril de ejecución mainnet
completo pero **hard-gated OFF**. Construir el carril NO desbloqueó capital real — sigue
requiriendo evidencia sostenida de testnet + arming manual explícito del operador.

**Cadena canónica de 5 gates fail-closed** — 3 gates puros de config viven DENTRO de
`assert_mainnet_safe()` (`backend_nautilus/live/execution_gate.py`); los otros 2 se
aplican en el call site de `scripts/run_live_nautilus.py`, ANTES de instanciar
`TradingNode` en la rama `elif args.mainnet_exec:`. Esta es la framing canónica —
si otro doc/código dice "4 gates" o mete el confirm-token dentro de
`assert_mainnet_safe`, ese texto está desactualizado; el docstring de
`execution_gate.py` es la fuente de verdad del código.

Gates 1-3 — dentro de `assert_mainnet_safe(environment, evidence_path, min_sessions)`:

1. `environment` resuelve a `LIVE`/mainnet (no `TESTNET`, no `None`).
2. `MAINNET_EXEC_ENABLED=true`.
3. `validate_mainnet_evidence(evidence_path, min_sessions)` retorna `True` — valida
   `MAINNET_EVIDENCE_PATH` (default `logs/mainnet_evidence.json`) derivado por
   `scripts/derive_mainnet_evidence.py` (nunca a mano). Schema:
   `{"sessions": [{"session_id", "net_pnl_usdt", "ended_at", "mode": "testnet",
   "execution_venue": "binance_testnet", "venue_order_ids": [...]}]}`. Cada sesión
   contada DEBE tener `mode == "testnet"`, `execution_venue == "binance_testnet"` y
   al menos un id de orden del venue no vacío en `venue_order_ids` (prueba de fills
   reales; una sesión `--testnet` con fills simulados o un snapshot viejo nunca
   cuenta). Además: `session_id` no vacío y distinto (dedupe), `ended_at` ISO-8601
   no futuro/no vencido según `MAINNET_EVIDENCE_MAX_AGE_DAYS` (default 30) y
   `net_pnl_usdt` numérico finito y `> 0`. Cuenta sesiones netas positivas
   `>= max(MAINNET_MIN_TESTNET_SESSIONS, 1)` (`MAINNET_MIN_TESTNET_SESSIONS` default
   20, el operador puede fijar otro valor; `<= 0` se trata como mis-configuración y
   **nunca** auto-pasa, fail-closed).

Gates 4-5 — en el call site (`scripts/run_live_nautilus.py`, fuera de
`assert_mainnet_safe`), estrictamente DESPUÉS de que gates 1-3 pasan:

4. `check_mainnet_confirm_token(args.confirm_mainnet, MAINNET_CONFIRM_TOKEN)` —
   comparación constant-time (`hmac.compare_digest`); si falta cualquiera de los dos
   valores o no matchean, `sys.exit(2)` antes de construir cualquier cliente.
5. `MAINNET_EXEC_DRY_RUN` handling: si no es explícitamente `"false"`, el gate queda
   `dry_run=True` (cero órdenes) — pass-through seguro, no un exit. Solo
   `MAINNET_EXEC_DRY_RUN=false` arma el envío real.

Cualquier gate que falla → `sys.exit(2)` (gates 1-4) o queda en dry-run (gate 5); ningún
`TradingNode` se construye si falla 1-4, y el mensaje de error identifica el gate sin
revelar valores de `BINANCE_API_KEY`/`BINANCE_API_SECRET`.

**Requisitos adicionales del arranque (fail-closed, fuera de los 5 gates):**
mainnet exige los mismos recibos frescos de latencia y robustez que paper/testnet y
rechaza `--allow-latency-unvalidated`/`--allow-robustness-unvalidated`; exige
`--session-id`; rechaza `interval`/`on_change`, `limit_fok`/`limit_ioc` y
`--native-brackets` antes de red/nodo (la negativa dice qué está cerrado y que la
levanta una tarea posterior que instale la protección en mainnet; la sesión
supervisada de testnet ya pasó el 2026-12-25); `--leverage` no puede superar
`MAINNET_MAX_LEVERAGE` (default 3); antes de construir con ejecución real verifica
por REST que el venue esté plano y abre el ledger de pérdida diaria UTC por
lane/cuenta (si el ledger es ilegible, está bloqueado por otra sesión o el kill
switch del día UTC sigue activado, se niega a armar).

**La cadena mainnet además REQUIERE `--session-id`** (JD round-1 fix F6): sin él,
`_resolve_session_paths` retorna los paths singleton legacy (compartidos con la
sesión paper); un run mainnet sin `--session-id` sería rechazado antes de construir
el `TradingNode`, para que el estado/kill-switch de mainnet nunca colisione con el
de paper.

**Flags/env confirmados en código** (`scripts/run_live_nautilus.py`, `backend_nautilus/live/config.py`):

- CLI: `--real` / `--mainnet-exec` (alias, mismo `dest=mainnet_exec`), `--confirm-mainnet <token>`.
  Mutuamente excluyente con `--testnet-exec` (`parser.error` si ambos).
- `MAINNET_EXEC_ENABLED` (default `false`), `MAINNET_EXEC_DRY_RUN` (default `true`).
- `MAINNET_MAX_POSITION_USDT` (100, vs 500 testnet), `MAINNET_MAX_DAILY_LOSS_USDT` (25,
  vs 50 testnet), `MAINNET_MAX_LEVERAGE` (3, vs 20 testnet), `MAINNET_USE_REDUCE_ONLY`
  (default `true`).
- `MAINNET_EVIDENCE_PATH` (default `logs/mainnet_evidence.json`), `MAINNET_MIN_TESTNET_SESSIONS`
  (default `20`).
- `MAINNET_CONFIRM_TOKEN` (sin default — debe setearlo el operador).
- Claves reales: `BINANCE_API_KEY` / `BINANCE_API_SECRET` (leídas SOLO en la rama mainnet,
  nunca fallback a `BINANCE_FUTURES_TESTNET_*`). Un chequeo de arranque aborta si alguna
  clave `BINANCE_FUTURES_TESTNET_*` coincide con la mainnet resuelta (mis-provisioning guard).

**Separación estricta MAINNET_*/TESTNET_***: cada rama lee solo su propio namespace de env
vars, sin fallback cruzado. Test dedicado (`test_testnet_var_cannot_arm_mainnet` /
`test_mainnet_var_cannot_arm_testnet`) verifica que setear un `TESTNET_*` no arma mainnet
y viceversa.

**HTTP nunca puede armar mainnet**: `POST /api/nautilus/live/start` solo acepta
`mode: "paper"` (default) o `mode: "testnet"` (agrega solo `--testnet`: datos de
testnet con fills simulados Sandbox/SimulatedExchange, nunca `--testnet-exec`);
cualquier otro
valor de `mode` (`"real"`, `"mainnet"`, etc.) → HTTP 400 antes de spawnear un subprocess.
El arming mainnet es exclusivamente CLI + variables de entorno del operador.

**Reconciliación de posición real — FAIL-CLOSED**: `_reconcile_real_state` (sibling de
`_reconcile_paper_state`) intenta leer el portfolio real del exchange al reiniciar con
`--real`/`--mainnet-exec`, pero esa lectura ocurre ANTES de `node.run()` — Nautilus
todavía no corrió la reconciliación de venue/cuenta en ese punto, así que el resultado
NO es una señal confiable del estado real del exchange (puede leer flat aunque haya
una posición real abierta). Por eso, a diferencia de `_reconcile_paper_state`, esta
función **nunca** auto-resume ni auto-flatten una posición real: **CUALQUIER posición
persistida en el restart** (independientemente de lo que reporte esa lectura pre-run)
hace que el carril **rehúse armarse** (`RealReconciliationRefusedError` → WARNING
fuerte → snapshot de diagnóstico `status=reconciliation_refused` en el snapshot de la
sesión → `sys.exit(2)`, todo antes de `node.run()`). El mismo refuse-to-arm aplica a la
anomalía "sin estado persistido pero el portfolio pre-run reporta OPEN". El único caso
que arma automáticamente es el fresh-start genuino (sin posición persistida, portfolio
pre-run flat). Un kill switch activado el mismo día UTC no se evita con una sesión
nueva: el ledger compartido por lane/cuenta la sigue rechazando; hay que esperar al
siguiente día UTC. El resume real mid-trade (reconciliación post-`node.run()` contra el
venue real) es un **follow-up documentado de Paso 5**, no implementado hoy. Los paths
paper/testnet nunca ejecutan esta reconciliación.

**Fidelity/determinismo**: el carril mainnet es un no-op total en backtest — no se
importa ni instancia durante `BacktestEngine` runs. Mismo patrón que el mecanismo de
rechazo de exits en testnet. `pytest backend/tests/test_backtest_determinism.py` no se ve
afectado (sin cambios en indicadores/señales/replay).

**Implementado vs. pendiente antes de armar capital real** (reconciliación estática
2026-11-05; fuente única para `docs/STRATEGY_PROMOTION_WORKFLOW.md` Step 5):

| Área | Implementado en código | Límite / pendiente real |
|------|------------------------|------------------------|
| Balance y equity visibles | `scripts/run_live_nautilus.py`, `_read_real_account_status`: lectura best-effort del venue y `account_status.source="venue"`; fallback explícito `"internal_ledger"` | Es telemetría, no certificación de la cuenta ni del control de pérdidas. `connected` no debe interpretarse como prueba de salud del socket del venue |
| Límite de pérdida diaria | Ledger persistente por lane/cuenta/día UTC (`backend_nautilus/live/daily_loss_ledger.py`): resultados realizados con comisiones más pérdida abierta; reinicios y `session_id` nuevos no resetean el presupuesto; ledger ilegible o bloqueado niega el arming; `--declare-daily-result <USDT>` registra un resultado realizado desconocido de una posición desaparecida | Usa el ledger de sesión/lane/cuenta, **no** el saldo/equity real del venue; las operaciones manuales en la misma cuenta no se cuentan (pueden desalinear el límite). El tope de posición cuenta exposición abierta + entradas en curso + orden nueva. Los límites bloquean entradas y no cierran posiciones por sí solos. El baseline de sesión sigue sembrado con `--capital` (re-anclaje al equity del venue deshabilitado a propósito, falta validar ambos lados) |
| Acceso a la API live | `backend_nautilus/api/live_routes.py`: token opt-in `RTB_LIVE_API_TOKEN` para mutaciones; guard adicional fail-closed para stop/flatten de sesiones identificadas como mainnet | Sin token, mantener la API en loopback. No presentar estos guards como autenticación de todos los endpoints ni como permiso para exposición pública |
| Venue plano y alertas | `scripts/flatten_venue.py` (testnet por defecto, solo lectura; `--flatten` exige confirmación; mainnet con `--mainnet` y su confirmación) y `scripts/data_freshness_monitor.py` / Fleet / lista de sesiones muestran muerte con posible posición, falla de protección, kill switch, retención de entradas y diferencia sin probar; el snapshot publica `open_orders` acotado | El supervisor nunca aplana por su cuenta: muestra el comando exacto. Si el proceso muere con posición abierta, el stop queda en Binance (probado en testnet); orden: detener el bot, mirar el venue y aplanar si hace falta. La primera lectura real del comando debe hacerse en testnet antes de usarlo en mainnet |
| Evidencia mainnet | `scripts/derive_mainnet_evidence.py` deriva el artefacto de snapshots de sesiones testnet completadas. `backend_nautilus/live/execution_gate.py` comprueba `mode=testnet`, prueba de venue (`execution_venue=binance_testnet` + `venue_order_ids`), PnL positivo finito, fechas válidas/frescas, `session_id` distintos y cantidad requerida | La herramienta existe; no prueba que se haya ejecutado ni que la evidencia actual sea suficiente. El agregado `logs/mainnet_evidence.json` no sustituye la evidencia por candidato/YAML de Campaign ni certifica autenticidad del venue. Seguí la `docs/REAL_OPERATION_GUIDE.md` para el paso a paso |

El carril está construido y gateado; **no está habilitado ni validado para capital real por
esta revisión documental**. Evidencia sostenida de testnet, configuración operativa y arming
manual siguen siendo requisitos separados. La reconciliación mid-trade permanece fail-closed
como se explica arriba; no volver a listar como ausentes la lectura de cuenta, los guards de API
o el generador de evidencia que ya tienen implementación.

## 5. Roadmap por fases

- **Phase 1 — Cutover de ejecución nativa** ✅ DONE (2026-06-05). `YAMLSignalStrategy → submit_order() → SimulatedExchange`; eventos `OrderFilled → PositionOpened → PositionClosed`.
- **Phase 2 — Métricas del event ledger + gates de determinismo/fidelidad** ✅ DONE (2026-06-05). Determinism ×3, wall-clock leak detector, env metadata, contrato de clasificación de resultados.
- **Phase 3 — Cache de screening + batch** — ✅ DONE para el flujo operativo actual: cache estricto Nautilus-native, `cache_mode` API/UI, Generator (AUTO/MANUAL/LLM) con Cribado por default (`use_nautilus=True`, `ed2ed5b`), pre-flight + build UI + promoción SCREENING→VALIDATED (B3 PR1–3). **PENDING, avance parcial:** benchmark targets estables (3.7) — el harness existe y se midió un preliminar serial de 100 estrategias × 2 días (mediana 12,89 s), con el costo dominante localizado en alimentar snapshots. El objetivo 100 × 30 permanece bloqueado: para el contexto auditado faltan 28 días de caché compatible; tampoco hay un criterio estable de aceptación validado. No extrapolar el preliminar como resultado mensual ni convertir los 90 s orientativos en SLA. Ver [estado y evidencia](PERFORMANCE_BENCHMARK_STATUS.md). **DONE (antes listado como pendiente):** paralelo Capa 3 (3.5 / B3 PR4) — ver la fila `Mass batch evaluator` de §4; y **retiro del `build_cache_incremental` legacy cache builder (3.8b)** — script + endpoint `POST /api/cache/build` eliminados (el frontend ya solo llamaba `build-nautilus`). El cache legacy quedó como **subsistema muerto** y, con el retiro del backtester legacy (LB-07), hoy está **físicamente borrado**: no tiene lector vivo (el resolver del Generator fue retirado como dead code), su builder dedicado (`build_cache_incremental.py` / `POST /api/cache/build`) fue eliminado en 3.8b, y su último productor (`run_backtest.py --build-cache-dir`, vía `DailyCacheBuilder`) **ya no existe** — los módulos del engine legacy (`replay`/`simulator`/`metrics`/`report`/`config`/`indicator_cache`) fueron borrados del repo. No hay forma de producir más cache legacy; `GET /api/cache/status` sigue solo como lector de metadatos por nombre de archivo (`coverage_method=filename_estimate`). Detalle completo en `CLAUDE.md` § "Indicator Stream Cache — LEGACY". **DONE:** retiro del path legacy `use_nautilus=false` del Generator (3.8a — 3.4/D2/D3: routing eliminado, `use_nautilus=false` → HTTP 400, motor legacy `worker_manual.py`/`GeneratorEngine.run` borrado, `2026-07-01`).
- **Phase 4 — Paper/live same-path replay gate** ✅ DONE (2026-06-12, SDD `nautilus-paper-native-same-path`). Data live grabada → replay por `BacktestEngine` reproduce señales/órdenes de paper; paper usa fills nativos.
- **Phase 5 — calibrated L2/Depth + queue/fill fidelity** ⏳ PENDIENTE. Follow-up separado de **calibrated book/queue/fill fidelity**, latency model y detectores depth restantes sobre datos históricos; no implementa ni reclasifica el carril `nautilus_l2_fill` ya shippeado. El **Módulo 3.2 Depth** sigue SCREENING-only y ni esta cola de calibración ni el carril EXPERIMENTAL conceden promoción a VALIDATED, paper, testnet o real.

### Criterio de "migration complete"

Se considera completa SOLO cuando TODO esto es verdad:
1. `YAMLSignalStrategy` emite órdenes Nautilus por default. ✅
2. Fills/PnL salen del `SimulatedExchange` / eventos Nautilus en backtest. ✅
3. Paper/live usan el mismo path de Strategy + ejecución que el backtest. ✅ (Phase 4)
4. El actor planner produce planes parity-equivalentes (probado por tests). ✅
5. Performance permite validar rangos útiles sin romper fidelity. ⏳ (benchmarks pendientes)
6. Evidencia de PnL sostenido en testnet antes de capital real (B5). El carril de
   ejecución (gates + reconciliación + endpoints read-only + refusal HTTP) está
   **construido y gateado OFF** (Paso 8, §4.3) — pero armar el gate no reemplaza
   la evidencia empírica: sigue ⛔ hasta acumular `MAINNET_MIN_TESTNET_SESSIONS`
   sesiones netas positivas en `logs/mainnet_evidence.json` y arming manual.

---

## 6. Fidelity Gates

**Quick path:**
1. `python scripts/run_fidelity_gates.py --gate-scope pr` — blocker local rápido.
2. `python scripts/run_fidelity_gates.py --gate-scope nightly` — characterization local más lento.
3. `.venv-nautilus/Scripts/python.exe scripts/run_full_nautilus_suite.py` — suite completa local; el estado queda en `logs/full_suite_status.txt`.

| Scope | Propósito | Semántica de bloqueo | Estado |
|-------|-----------|----------------------|--------|
| `pr` | Blocker rápido sobre cobertura fixture-safe | Hard-block en fallos de gate seleccionados | Activo; referencia 22 de 487 archivos (465 fuera) |
| `nightly` | Suma characterization 3 días × 2 estrategias + reporte JSON | Hard-block en paridad estructural; divergencia de PnL es diagnóstico | Manual-only; referencia 23 de 487 archivos porque agrega `test_native_parity_multiday.py` (464 fuera) |
| `full-suite` | Ejecución completa de `backend_nautilus/tests` | Resultado del proceso completo, con guard fail-closed contra cache build | Tarea Windows local diaria a las 03:00 |

> **Política de cobertura local:** GitHub Actions permanece intencionalmente disabled/manual-only. La cobertura amplia se ejecuta mediante la tarea Windows local diaria que invoca `scripts/run_full_nautilus_suite.py`; el runner no registra la tarea. Los gates verdes de PR o nightly no son evidencia de suite completa. El guard evita lanzar la suite mientras `build_cache_nautilus.py` está activo o cuando la inspección de procesos es indeterminada; algunos tests leen datos/cache del repo, por lo que no se afirma aislamiento universal.

**Hard-blocking vs diagnóstico:**
- **Paridad estructural** (trade-count, secuencia de dirección, orden de timestamps, exit-reason mapeado) → **hard-blocking.**
- **Divergencia de PnL / win-rate** → **solo diagnóstico.** `compat_fixed_slippage` y `nautilus_trade_fill` usan fill models distintos, divergen económicamente por diseño. Exigir igualdad de PnL sería un gate falso.
- **Data nightly local faltante** → `status: "untested"`, `reason: "missing_data"`; nunca pasar en silencio.

**Gates activos:** determinism ×3 · sin wall-clock leaks · env metadata (wrong-env → `untested`, no bloquea) · clasificación de resultados (`VALIDATED`/`SCREENING`/`EXPERIMENTAL`/`BLOCKED`) · split pr/nightly · compat-vs-native event sanity · **planner parity** (dependency plan == full plan de 27 actores canónicos, byte-exact; probado nightly matrix + per-run guard). **Pendiente:** gate de benchmark de performance estable; la [medición parcial 100 × 2](PERFORMANCE_BENCHMARK_STATUS.md) no cierra ese requisito ni la carga 100 × 30.

> **Nota B2:** B2 es un milestone de *characterization*, NO de igualdad de PnL. La segunda estrategia de PR es `05142026_test_generator_manual_vah_position_only` (no `momentum_long`, que depende de indicadores depth que Nautilus precise aún no tiene). No implica readiness de B4/B5.

Esquema del reporte de characterization (`results/parity_characterization/<run-date>.json`): top-level con `run_date`, `gate_scope`, `grid.{days,strategies}`, `cells[]`, `aggregate.{by_strategy,by_day,overall}`. Cada `cell` lleva `day`, `strategy`, `status`, `structural_parity.{trade_count_ok, direction_sequence_ok, timestamp_order_sane, exit_reasons_ok}` y `pnl_divergence.{median_pct, p95_pct, max_pct, sign_flip_rate}`.

### 6.1 Verificación manual del motor (2026-07-18)

Corrida de verificación (NO edge — chequeo de funcionamiento del motor) con 3 estrategias no-depth propias × 3 modos, con trades reales. **9/9 runs `VALIDATED`, reconciliación exacta (max_abs_diff ~1e-13), cero crashes.**

| Test | Estrategia (ventana) | Cribado | Replay compat | Replay Nautilus | Gap compat→native |
|------|----------------------|---------|---------------|-----------------|-------------------|
| A | `enginetest_a_vwap_long` (Jan 15-16, 2d) | 52 tr / −49,97 | 52 tr / −49,97 (**≡**) | 52 tr / −44,31 | **+5,66** |
| B | `enginetest_b_cvd_long` (Mar 10-12, 3d) | 124 tr / −60,19 | 124 tr / −60,19 (**≡**) | 124 tr / −48,75 | **+11,44** |
| C | `enginetest_c_rsi_long` (May 10-15, 6d)\* | 101 tr / −71,53 | 98 tr / −70,28 | 98 tr / −60,70 | **+9,58** |

\* C se corrió en un **git worktree aislado** (checkout de un commit limpio) porque una sesión paralela mutaba el árbol de trabajo y el staleness guard del Cribado (correctamente) marcaba el cache como stale.

Confirmaciones:
- **Cache fiel (sin regresión del re-cacheo):** Cribado ≡ Replay compat **bit-idéntico** en A y B (indicadores warmup-insensibles: `price_above_vwap_session`, `cvd_direction`).
- **Cribado es aproximado (warmup):** en C, Cribado (101 tr) ≠ compat (98 tr) por 3 trades — el cache tiene RSI *warmed* cross-day, el replay de la ventana arranca con RSI *cold-start* ⇒ 3 entradas al borde de `rsi_5m < 40` se voltean. NO es bug; para paridad exacta, el replay de validación debe incluir días de warmup previos.
- **Gap compat↔native by-design:** mismas entries, distinto fill de exits (native intrabar brackets, ADR-0009). Native consistentemente menos negativo (+5,66 / +11,44 / +9,58). Confirma la política del gate: PnL es diagnóstico, no hard-block.
- **Velocidad:** Cribado 2-6s (screening) · Replay ~246-391 s/día · compat ≈ native en wall-time · Cribado ~236× más rápido.

**Known issue — ✅ RESUELTO (era: "NO aplicado — fix propuesto"):** `CacheStorage.load_range_strict` cargaba TODO el rango en memoria de una (`[self.load_strict(k) for k in keys]`) ⇒ `MemoryError` en rangos largos (6 meses / 176 días ≈ 3,4 GB), no-determinístico bajo presión de RAM (supervisor en paralelo). Runs cortos (2/3/6 días) nunca estuvieron afectados. **Fix aplicado tal cual estaba propuesto**: iterador lazy día-a-día, con el preflight de cobertura corriendo EAGER para que `CacheMissError`/`CacheStaleError` sigan levantando exactamente donde levantaban (no diferidos al primer `next()`). Ambos call sites del evaluador consumen en una sola pasada y acumulan `validated_dates`/provenance de warmup al vuelo, sin retener los snapshots decodificados. Medición independiente sobre días sintéticos (40 días × 288 snapshots × 400 keys): pico **534,8 MB → 30,4 MB (17,6×)**, con los 11.520 snapshots visitados idénticos en ambos caminos. Tests: `backend_nautilus/tests/test_cache_range_streaming.py`.

**Gotcha de fixtures:** una YAML no dispara si el `stop_loss` resuelve a `None` (naked-SL ⇒ downgrade a HOLD en `yaml_signal_strategy._evaluate`) o si `enabled: false`. Para tests de motor usar `stop_loss: {type: fixed_pct}` y `enabled: true`. Fixtures en `backend/signals/strategies/enginetest_{a,b,c}_*.yaml`.

### 6.2 Historical UI-driven three-mode verification (2026-07-18)

This section preserves bounded historical evidence from commit `f239bf3` (Engram
observation `#2817`). It describes runs made in an isolated clean worktree at commit
`c99d23c`; it does **not** claim that the same data, cache, or runtime is available or
reproducible in the current checkout.

- Two non-depth YAML strategies were each launched through the UI in all three modes:
  Cribado, Replay compat, and Replay Nautilus. All six runs completed without a crash.
- Test 1 used `05152026_diagnostic_vwap_tap_fidelity` over 2026-01-15 through
  2026-01-16 and produced 27 trades in every mode. Cribado and Replay compat both
  reported PnL -79.24; Replay Nautilus reported -66.17.
- Test 2 used `enginetest_a_vwap_long` over 2026-03-10 through 2026-03-12 and
  produced 109 trades in every mode. Cribado and Replay compat both reported PnL
  -29.51; Replay Nautilus reported -22.83.
- Cribado and Replay compat were bit-exact for these warmup-insensitive cases. The native
  PnL gap was expected because the fill models differ by design.
- Result classes were honest: `SCREENING` for Cribado, `COMPAT` for Replay compat, and
  `EXPERIMENTAL` for Replay Nautilus because `gate_status=untested`.
- Test 1 used the saved-strategy selector. Test 2 used direct YAML input, for which the
  UI correctly blocked launch until YAML validation completed. The browser console
  recorded zero errors.
- Absolute runtimes were intentionally excluded as benchmark evidence because the host
  CPU was saturated during the runs.
- The temporary worktree, processes, and junctions used for the run were removed after
  evidence capture.

---

## 7. Qué NO se acepta como solución final

- Optimizar sacando actores "porque esta YAML no los usa" sin planner genérico + pruebas de paridad.
- Declarar fidelity completa mientras los fills salgan de `TradeSimulator` en vez de Nautilus.
- Ajustar indicadores para que cuadre una estrategia concreta.
- Usar resultados de un plan minimal experimental como prueba de edge.
- Confiar el cache (Carril A / SCREENING) como prueba final de edge.
- Soportar multi-estrategia concurrente en un mismo backtest (divergencia documentada; lo normal es per-estrategia aislada).

---

## 8. Punteros a artefactos

| Artefacto | Path | Propósito |
|-----------|------|-----------|
| Uso operativo (CLI/API/UI, cache, benchmark) | `docs/NAUTILUS_BACKTESTER_USAGE.md` | Contrato de operación actual |
| Ladder de promoción | `docs/STRATEGY_PROMOTION_WORKFLOW.md` | backtest → screening → paper → testnet → real |
| Módulo 3.3 técnico | `docs/MODULO_3_3_TECHNICAL_INDICATORS.md` | 150 indicadores técnicos nativos (30 keys × 5 TFs) |
| Contexto histórico de migración | `docs/archive/MIGRACION_NAUTILUS.md` | Narrativa original (superseded) |
| Actor planner | `backend_nautilus/backtest/actor_planner.py` | Selección de actores dependency-aware |
| YAML Strategy | `backend_nautilus/signals/yaml_signal_strategy.py` | Intérprete de estrategias |
| Trade Simulator | `backend_nautilus/backtest/simulator.py` | Baseline compat legacy (solo regresión de backtest) |
| Cache canónico | `backend_nautilus/backtest/cache.py` | Indicator cache strict-key |
| Specs SDD | `openspec/specs/{execution,fidelity,indicator-cache}/spec.md` | Requisitos de ejecución/fidelity/cache |
