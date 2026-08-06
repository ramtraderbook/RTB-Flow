# RTB-Flow v1.0 — CLAUDE.md

**RTB-Flow v1.0** (RamTraderBook Flow) — Sistema de trading algorítmico basado en Order Flow y datos de Nivel 2 para BTCUSDT Perpetual Futures de Binance.

**Propietario:** Ramiro (@ramTraderBook) — trader con ~9 años de experiencia.
**Web:** https://ramtraderbook.com/ · **X:** https://x.com/ramTraderBook · **Telegram:** @Ramtraderbook

---

## Prioridades del Proyecto (orden estricto)

1. **Bots de trading rentables** — Objetivo principal. Todo el desarrollo debe orientarse a producir estrategias automatizadas que generen retornos consistentes.
2. **AI Analysis Engine** — Herramienta de lectura personal para Ramiro. Provee contexto macro y de mediano/largo plazo. **NO alimenta al Motor de Señales, NO influye en bots, NO participa en la cadena de ejecución.**
3. **Plataforma de visualización** — Herramienta de monitoreo y debug, no el producto final.

### Dos horizontes operativos independientes

**Operativa automatizada (scalping e intradía) — PRIORIDAD ALTA:**
Bots ejecutan operaciones cortas (scalping/intradía). Para decidir consumen datos objetivos de TODOS los timeframes: aggTrades tick-by-tick, DOM live, niveles de TFs mayores (VWAP diario/semanal, Volume Profile, VPOC, VAH/VAL, OI). Lo que define la operativa es el horizonte de ejecución corto, no una restricción de datos. Las decisiones las toma el Motor de Señales por convergencia directa de los Módulos 3.0/3.1/3.2. Sin AI.

**Análisis con IA (mediano/largo plazo) — COMPLEMENTARIO, SOLO LECTURA:**
AI Analysis Engine (default `claude-sonnet-5`, selector de 8 modelos vía OpenCode Zen) analiza en **horizonte swing** con indicadores acumulados, DOM 30s/SQLite y contexto macro. La estructura de fondo se lee en 1W/1M, pero el escenario que emite declara una validez de **3 a 10 días** — no es un análisis de meses ni de intradía. Los niveles del plan salen SOLO de fuentes estructurales (muros DOM **persistentes** con ventana de 168h, VP 1D/1W/1M, naked VPOCs, VWAP semanal/mensual, máximos/mínimos semanales) — nunca del snapshot instantáneo del DOM ni del 1H. Output exclusivo para lectura personal de Ramiro. Independiente de la operativa automatizada. Ver `docs/AI_MODULE.md` § "Horizonte swing".

---

## Reglas Críticas (no violar)

- **Si hay conflicto scalping vs swing → siempre priorizar scalping.**
- **Módulo AI nunca se conecta al Motor de Señales** ni condiciona la generación/evaluación de señales.
- **Los módulos de indicadores y el Motor de Señales son AGNÓSTICOS al origen de datos.** El mismo código funciona en live y backtesting. Solo cambia de dónde vienen los datos y a dónde van las órdenes.
- **FIDELITY backtest ↔ live/paper/real es INVIOLABLE.** Ver sección "Fidelity" más abajo. El propósito del backtester es validar estrategias que luego operarán en real. Si el backtester miente, todo lo demás es humo.
- **El backtester debe ser DETERMINÍSTICO.** Mismo código + mismos datos + misma config → bit-exact las mismas métricas. Si dos runs idénticos divergen, hay un bug. Tests en `backend/tests/test_backtest_determinism.py`.
- **Cribado (cache) NUNCA para PnL/WR.** El modo Cribado solo responde "¿genera señales?" (entry_times). Su PnL/WR es **aproximado** porque los exits se deciden al cierre de vela 5m (low/high/close), no tick por tick — gap by-design contra el Replay Nautilus. NUNCA rankear ni promover estrategias por el PnL/WR del Cribado.
- **Finalistas SIEMPRE con Replay Nautilus.** Cualquier estrategia que vaya a paper/real se valida con un fresh Replay Nautilus (`nautilus_trade_fill`, fills del `SimulatedExchange`), sin flags de cache.
- **La fidelidad se audita abriendo TRADES reales**, no solo gates/spot_check. Un gate que compara dos salidas del MISMO code path (snapshot-vs-snapshot) es ciego a los bugs de ese path. Comparar entry/exit prices trade-por-trade contra la verdad independiente.
- Las estrategias YAML (Paso 7) se diseñan primero para scalping (5m) e intradía (15m/1h). Swing es baja prioridad.
- **El edge se valida en dos pasos (motor Nautilus):** primero se FILTRAN candidatos con el modo **Cribado** (cache, rápido, solo "¿genera señales?") y luego se CONFIRMA el PnL de los finalistas con **Replay Nautilus** (fills del `SimulatedExchange`, fiel a paper/real). Ver "Terminología canónica de backtesting".
- DepthRecorder 30s/SQLite sirve al Módulo AI y monitoreo live. **Si está caído, el Módulo AI pierde su fuente PRIMARIA de niveles DOM** (muros persistentes) y degrada a Volume Profile/VWAP/price levels — lo declara en el prompt y en `confidence_metadata.persistent_depth`, nunca lo sustituye en silencio con el snapshot instantáneo. (DepthHFRecorder 1s/Parquet es del motor Legacy; el Módulo 3.2 Depth está portado a Nautilus SOLO como DOM/WALLS/STACKING/EXHAUSTION, SCREENING-tier — el resto, en `docs/BACKTEST_INDICATOR_TIERS.md`, sigue siendo deuda técnica.)
- **Nunca** agregar `Co-Authored-By` ni atribución AI en commits. Conventional commits únicamente.
- **Nunca** hacer build después de cambios.
- **Nunca** usar `cat`/`grep`/`find`/`sed`/`ls`. Usar `bat`/`rg`/`fd`/`sd`/`eza` (instalar via brew si falta).

---

## Fidelity Backtester ↔ Live/Paper/Real (CORE)

El backtester existe para encontrar estrategias con edge que luego operarán **con dinero real**. Si el comportamiento del backtester diverge del de live aunque sea sutilmente, el "edge" detectado en histórico es ilusorio y el sistema entero pierde sentido. Por eso esta es la regla más importante del proyecto.

### Principios

> Los ejemplos de código de abajo usan nombres del motor **Legacy** (`GeneralModule`, `process_trade_sync`, `replay._replay_precise`) a modo ilustrativo. Los **principios son universales** y el motor Nautilus los hace cumplir vía sus actores (`backend_nautilus/indicators/`) y el replay de aggTrades.

1. **Una sola fuente de tiempo: sim-time del exchange.** Cualquier decisión que afecte indicadores publicados, señales generadas, throttling, ventanas o resets debe basarse en `trade["timestamp"]` (= wall-clock en live ≡ sim-clock en backtest). **Prohibido** `time.monotonic()` o `datetime.now()` en código que afecte la salida del pipeline. Helper estándar: `BaseIndicatorModule._now_ms()` — en backtest retorna sim-time, en live retorna wall-clock.

2. **Un solo código path para indicadores.** Modules como `GeneralModule`, `OrderFlowModule`, `DepthModule` corren idéntico en backtest y live. Lo que cambia es:
   - **En live**: trades llegan vía WS (`ws_manager` → `process_trade`).
   - **En backtest**: trades se reproducen desde aggTrades parquet (`replay._replay_precise` → `process_trade_sync`).
   - Ambos paths invocan los mismos métodos de los sub-calculadores. No hay branches "if backtest do X else do Y" en la lógica de indicadores.

3. **Throttles por sim-time, no wall-clock.** Patrón canónico:
   ```python
   now = self._last_trade_ts_s if self._backtest_mode else time.monotonic()
   if now - self._last_throttle_ref >= THROTTLE_S:
       self._last_throttle_ref = now
       self._do_publish()
   ```
   En live, `_last_trade_ts_s` también avanza con cada trade — el comportamiento es idéntico al de `time.monotonic()` durante operación normal. En backtest, garantiza determinismo + reproducibilidad de live.

4. **Tests de determinismo son obligatorios.** Cualquier PR que toque módulos de indicadores, replay, signal_engine o backtester debe pasar `backend/tests/test_backtest_determinism.py` sin excepciones. Si un test falla, hay un wall-clock leak en alguna parte.

5. **Tests de fidelity para optimizaciones.** Si se optimiza un cálculo (caching, vectorización, etc.), agregar test que compare output del path optimizado vs path original sobre datos sintéticos. Ejemplo: `backend/tests/test_bar_stats_cache_fidelity.py`.

6. **Backtester valida → Paper trading → Real.** El módulo de Paso 9 (paper trading) replica la fidelity entre backtest y live. Solo cuando una estrategia tenga edge consistente en backtester Y se replique en paper sobre datos live, pasa a Paso 10 (capital real). Romper fidelity en cualquier punto invalida los pasos siguientes.

### Anti-patrones (NO HACER)

- ❌ `time.time()` o `datetime.now()` para timestampar valores que el signal_engine va a leer.
- ❌ `time.monotonic()` para throttling de publicación dentro de `process_trade_sync` (rompe determinismo).
- ❌ "Optimizaciones" en backtest que NO se aplican en live (ej: saltarse sub-calculadores). Si se omite algo en backtest, se debe omitir en live también — o no se omite en ninguno.
- ❌ Branches `if backtest_mode: ...` dentro de la lógica de indicadores. Solo se aceptan en helpers de tiempo/IO (como `_now_ms()`).
- ❌ Tests que pasan en live pero no en backtest (o viceversa) — eso ya es una violación de fidelity.

---

## Arquitectura

El mismo set de indicadores y el mismo Motor de Señales corren en **live** (datos por WS) y en **backtest** (datos por replay de aggTrades parquet) — son AGNÓSTICOS al origen de datos. Lo que cambia es de dónde vienen los datos y a dónde van las órdenes.

```
BINANCE (WebSocket + REST)
    │
    ▼
CAPA DE DATOS  ── live: WS/REST  ·  backtest: replay aggTrades parquet
    │
    ├──→ MÓDULO 3.0 — General (VWAP, VPOC, VAH/VAL, OI, Net L/S, Volume, Trade Activity)
    ├──→ MÓDULO 3.1 — Order Flow (Delta, CVD, Absorción, Imbalance, Trapped, Sweep)
    ├──→ MÓDULO 3.3 — Technical (indicadores técnicos derivados; ver docs/MODULO_3_3_TECHNICAL_INDICATORS.md)
    │
    └──  MÓDULO 3.2 — Profundidad (DOM, Pulling, Stacking, Walls, Spoofing, Layering, Exhaustion)
              Motor Legacy: TODO (live + AI Engine), vía `BookTracker`.
              Motor Nautilus: DOM + WALLS + STACKING + EXHAUSTION (bucketed)
              + LAYERING (feed L2 crudo, piloto) portados (SCREENING-only,
              Cribado; no VALIDATED/paper/real hasta P1.3 fills book-aware).
              Pulling/Spoofing/Flipping/LTHT/absorption_passive siguen sin
              portar (deuda técnica) — el feed L2 crudo que los desbloquea
              ya existe, falta re-autoría por-detector — ver
              docs/BACKTEST_INDICATOR_TIERS.md y
              docs/NAUTILUS_L2_DEPTH_FEED_DESIGN_SPIKE.md.
              ├──→ DepthRecorder 30s/SQLite   (monitoreo live + AI Analysis Engine)
              └──→ DepthHFRecorder 1s/Parquet (acumulación, modo `full` legacy)
    ▼
INDICATOR REGISTRY (~750+ indicadores)
    ▼
MOTOR DE SEÑALES — Modo Mercado + Convergencia de Indicadores (agnóstico al motor)
    │
    ├──→ MOTOR NAUTILUS (CANÓNICO) — backend_nautilus/, 27 actores 3.0+3.1+3.3
    │      canónicos + hasta 4 actores 3.2 SCREENING-only (DOM/WALLS/STACKING/
    │      EXHAUSTION) cuando la estrategia los referencia
    │      ├─ Cribado (cache)      → filtrar candidatos (solo señales)
    │      ├─ Replay compat        → fills TradeSimulator (baseline/debug)
    │      └─ Replay Nautilus      → fills SimulatedExchange (FIEL a paper/real) ← default
    │             └──→ Live paper / testnet / real (en progreso)
    │
    └──→ MOTOR LEGACY — backend/, supervisor 24/7 + FastAPI + AI Engine + Generator routes (screening SIEMPRE Cribado vía Nautilus; el opt-out legacy `use_nautilus=false` está RETIRADO ⇒ HTTP 400)
           Backtester fast/precise/full — en retiro, NO para estrategias nuevas
```

---

## Stack

**Backend (Python 3.11+):** FastAPI, websockets (no python-binance), httpx, aiosqlite, pydantic-settings, pandas+pyarrow+numpy, pyyaml, anthropic≥0.40, requests (CLI/supervisor).

**Frontend (React 19):** Vite, TailwindCSS (tema dark trading), Zustand, Native WebSocket API.

**Fuentes de datos:**
- **WS:** `btcusdt@aggTrade`, `btcusdt@depth@100ms`, `btcusdt@markPrice@1s`, `btcusdt@forceOrder`
- **REST polling:** Open Interest 60s · Top Trader Ratios 5min · OB Depth 5%/10% 30s
- **Históricos:** Binance Data Vision (aggTrades bulk), REST (klines, OI histórico)

---

## Estructura de Carpetas

```
RTB-Flow-v1.0/
├── .env, requirements.txt, CLAUDE.md, README.md, pytest.ini
├── manual/                        # Manual técnico exhaustivo (ver "Documentación del Proyecto")
├── docs/                          # Docs operativas por módulo + ADR/ (ver "Documentación del Proyecto")
├── backend/                       # MOTOR LEGACY (en retiro — supervisor, FastAPI, AI Engine, LLM Generator)
│   ├── main.py, config.py
│   ├── binance/                   # ws_manager, rest_client, stream_parser
│   ├── engine/                    # aggregator, delta, vwap, dom, ...
│   ├── indicators/
│   │   ├── base.py                # BaseIndicatorModule, IndicatorRegistry, IndicatorValue
│   │   ├── general/               # MÓDULO 3.0
│   │   ├── orderflow/             # MÓDULO 3.1
│   │   └── depth/                 # MÓDULO 3.2 (BookTracker = CORE)
│   ├── recorder/                  # depth_recorder.py + depth_hf_recorder.py
│   ├── signals/                   # Motor de Señales (engine, exit_manager, freshness, ...)
│   │   └── strategies/            # YAMLs (momentum, absorption_fade, squeeze_breakout, ...)
│   ├── backtest/                  # config, data_*, replay, simulator, metrics, report
│   ├── ai_analysis/               # collector, dom_processor, prompt_builder, claude_client, ...
│   ├── generator/                 # GeneratorEngine, llm_designer, archetypes
│   ├── llm/                       # LLMProvider, AnthropicProvider, OpenCodeZenProvider, factory
│   ├── api/                       # routes, ws_server, generator_routes
│   ├── storage/                   # database.py (SQLite)
│   ├── utils/                     # logger, formatters, indicator_scheduler
│   └── tests/                     # pytest scope (ver sección Tests)
├── backend_nautilus/              # MOTOR NAUTILUS (CANÓNICO — todo desarrollo nuevo)
│   ├── indicators/                # ACTORES: general/ (3.0) + orderflow/ (3.1) + technical/ (3.3) + depth/ (3.2 DOM/WALLS/STACKING/EXHAUSTION, SCREENING-only)
│   ├── registry/                  # adapter, bridge (Indicator Registry ↔ Nautilus)
│   ├── backtest/                  # BacktestEngine, cache (Cribado), simulator (TradeSimulator/compat)
│   ├── live/                      # TradingNode, FreshnessTracker, OI polling (paper/testnet/real)
│   ├── signals/                   # YAMLSignalStrategy (Nautilus)
│   ├── generator/, api/, utils/, tests/
├── frontend/src/                  # components, hooks, stores, pages, styles, utils, config, test
├── tests/                         # Tests del LLM Generator (FUERA del pytest.ini default — ver Tests)
├── scripts/                       # download_history, run_backtest, depth_recorder_cli, llm_generator, supervisor
├── logs/                          # signals/, supervisor.log, backend.log, frontend.log
├── data/                          # [GITIGNORED] btcusdt/{aggTrades,klines_1m,oi_history,depth_snapshots}, depth_history.db
└── results/                       # [GITIGNORED] Resultados de backtests
```

---

## AVISO: Arquitectura de dos motores

> **backend/** — LEGACY. Motor original Python puro. Sigue activo para supervisor 24/7, FastAPI, AI Engine y rutas del Generator (código en `backend/generator/`, pero screening default = Nautilus Cribado). NO modificar sin necesidad. Ver `docs/DEPRECATION_BACKEND_OLD.md`.
>
> **backend_nautilus/** — CANÓNICO. Motor nuevo NautilusTrader. Backtest + live paper trading. Todo desarrollo nuevo va acá.
>
> **Guardrail crítico:** la migración NO se considera completa hasta que `YAMLSignalStrategy` envíe órdenes Nautilus y los fills/PnL salgan de `SimulatedExchange`/eventos Nautilus. El `TradeSimulator` actual es modo compatibilidad/paridad, no la ejecución final.
>
> Comandos Nautilus: `scripts/run_backtest_nautilus.py` / `scripts/run_live_nautilus.py` (con `.venv-nautilus`).
> Ver `docs/NAUTILUS_BACKTESTER_USAGE.md` para operación actual, `docs/NAUTILUS_STATUS.md` para estado/roadmap/gates, y `docs/archive/MIGRACION_NAUTILUS.md` solo como contexto histórico.
> Ver `docs/STRATEGY_PROMOTION_WORKFLOW.md` para el ladder de promoción backtest → screening → paper → testnet → real (gates y blockers en cada paso).

### Terminología canónica de backtesting (usar SIEMPRE — evita confusión)

**2 MOTORES:**
- **Motor Legacy** (`backend/`) — motor viejo, desde 0. Corre supervisor 24/7, FastAPI, AI Engine, LLM Generator. NO para estrategias nuevas. En retiro. (AI Engine, supervisor y FastAPI NO afectan fidelidad del backtest; el LLM Generator SÍ → debe usar Nautilus modo Cribado.)
- **Motor Nautilus** (`backend_nautilus/`) — CANÓNICO. Es **UN solo motor** (NautilusTrader `BacktestEngine`) con **3 MODOS** que se eligen (NO son 3 motores — comparten todo el stack):

| Modo | Qué hace | Flag | Fidelidad |
|------|----------|------|-----------|
| **Cribado (cache)** | Filtro rápido desde snapshots 5m. Solo "¿genera señales?"; **NUNCA confiar PnL/WR** | `--use-nautilus-cache` (+compat) | ❌ aproximado (exits al cierre de vela 5m, no tick — gap by-design) |
| **Replay compat** | Ticks→indicadores; fills con `TradeSimulator` (baseline) | `--execution-mode compat_fixed_slippage` | ⚠️ baseline, no fiel a real |
| **Replay Nautilus** | Ticks→indicadores; fills del `SimulatedExchange` (default) | `nautilus_trade_fill` (default) | ✅ **el fiel a paper/real** |

**Ladder:** Cribado (filtrar candidatos) → Replay Nautilus (validar PnL de finalistas) → paper → real. Replay compat = solo debug/baseline.

**Nuance "usa ticks":** el Replay Nautilus usa ticks SOLO para construir indicadores (los actores procesan cada aggTrade). Los **exits (SL/TP) por DEFAULT** ahora son **native intrabar bracket exits** (ADR-0009): SL/TP1/TP2 se submitean como órdenes nativas reduce-only al `SimulatedExchange`, que las llena **intrabar en el orden real de los ticks** (OCO/cancel, partial, condition exits y trailing nativo incluidos; determinístico). El escape hatch reversible es `--legacy-bar-exits`, que vuelve a la heurística legacy de cierre de vela 5m (`low→high→close`). **Esto aplica SOLO a BACKTEST.** El path **LIVE (paper/testnet/real) se mantiene fijo en el comportamiento legacy** (bar-close heuristic) independientemente de `BacktestConfig.native_bracket_exits` — `YAMLSignalStrategy` pinea `_native_bracket_exits=False` cuando `config.live_mode=True`, sin excepción, hasta que el owner valide explícitamente los native brackets contra fills reales de paper (Default B). Ver `docs/ADR/ADR-0009-native-intrabar-bracket-exits.md` (no confundir con ADR-0008, que es la sonda separada, aún BLOQUEADA, del clear-timing de `_current_position`), `openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/` y `docs/NAUTILUS_BACKTESTER_USAGE.md`.
>
> **Honestidad (Default B, no sobre-vender):** como el backtest (native brackets) y el live (bar-close MARKET legacy) resuelven los exits con **modelos distintos**, el **Replay Nautilus NO es bit-idéntico al live** para la misma señal — y no lo será hasta que los native brackets se validen en paper (Default B). Gap por-trade medido (auditoría sobre el fixture committeado de 50k aggTrades): en condiciones normales es **chico** (centavos a pocos USDT, decenas de segundos), pero en **eventos rápidos de SL** (el precio barre el stop intra-vela) puede ser **mayor** — el native llena intrabar en el tick real que cruzó el nivel, el legacy bookea al `low→high→close` de la vela 5m. Es divergencia **by-design y ya aceptada** (es la razón misma del gate). No tratar un PnL de Replay Nautilus como predicción bit-a-bit del live hasta Default B. (Los breakdowns de WR por-razón ahora sí son label-consistentes entre carriles para un stop movido por trailing — ambos bookean `trailing_stop`: FIX G etiqueta el carril bar-close/live en `ExitManager.check_exit` step 1 (`exit_manager.py`) Y el carril native on-fill del backtest default en `on_order_filled` (`yaml_signal_strategy.py`, vía `_bracket_sl_trailing_raised`) — pero paridad de label ≠ paridad de fill, ni de precio ni de PnL.)

**DOS `simulator.py` (no confundir):** `backend/backtest/simulator.py` = simulador del **motor Legacy**. `backend_nautilus/backtest/simulator.py` = `TradeSimulator`, un **modelo de fills DENTRO de Nautilus** (portea lógica legacy, rol compat/baseline). **`TradeSimulator` NO es el motor Legacy.**

---

## Estado del Proyecto

> **Leyenda de estado (pasos operativos 8-10).** Se distingue el **CARRIL** (infraestructura construida y funcional) del **MILESTONE** (una estrategia validada realmente operando). Un carril puede estar ✅/🟡 mientras su milestone sigue ⏳/⛔ — no es contradicción. `✅` hecho · `🟡` carril listo, milestone pendiente · `⏳` no empezado / pendiente · `⛔` bloqueado.

| Paso | Descripción | Estado |
|------|-------------|--------|
| Paso 1 | Conexión Binance + Motor de Datos | ✅ |
| Paso 2 | Frontend React básico | ✅ |
| Módulo 3.0/3.1/3.2 | Indicadores General/OrderFlow/Depth | ✅ |
| Paso 4 | Motor de Señales (convergencia directa) | ✅ |
| Paso 5 | Motor de Backtesting Legacy (fast/precise/full) — en retiro, ver Nautilus | ✅ |
| Módulo AI | AI Analysis Engine | ✅ |
| DepthRecorders | 30s/SQLite + 1s/Parquet | ✅ |
| Supervisor | 24/7 (backend + HFRecorder + frontend) | ✅ |
| LLM Generator | Pipeline v2 — arquetipos semánticos, validación R01-R08+RA01, subprocess worker | ✅ |
| **Nautilus backtester** | **backend_nautilus/ — BacktestEngine + actores 3.0/3.1/3.3; `nautilus_trade_fill` default; Cribado cache + Generator default (`use_nautilus=True`, `ed2ed5b`); gates CI. Ver `docs/NAUTILUS_STATUS.md`.** | **✅ (pendiente: B3 PR4 paralelo, benchmark targets, Phase 5 L2/depth. Opt-out legacy retirado: `use_nautilus=false` ⇒ HTTP 400)** |
| **Nautilus live** | **TradingNode + FreshnessTracker + OI REST polling; paper `nautilus_trade_fill` nativo (Phase 4 ✅); testnet automation B4 ✅; carril mainnet construido y gateado OFF (Paso 8). Ver `docs/NAUTILUS_STATUS.md` §4.3.** | **✅ paper + testnet · ✅ mainnet lane built (gated) · ⛔ B5 validación empírica capital real** |
| Paso 6 | Sensibilidad y Robustez — Familia A (bootstrap/MC/DSR/PBO/what-if) + Familia B (WFO purged folds + Optuna) + Fase C (stress scenarios) MERGEADAS a master; frontend `/robustness` (RobustnessPanel + `WfoFoldsTable` + `SensitivityHeatmap` + `ScenarioStressTable`) mergeado; **gate 6C `promotion_gate` cableado en DOS carriles con políticas DISTINTAS (Finding F, judgment day round de fix — no confundir una con la otra): el carril launcher (`_check_robustness_receipt`, `scripts/run_live_nautilus.py`, paper/testnet-exec) es hard-gate fail-closed; el carril del LLM Generator (`backend/api/generator_routes.py:~1725-1734`, `check_robustness_receipt` sobre `POST /strategies/{id}/save`) es strict-on-evidence/defer-on-absence — SOLO bloquea un receipt FRESCO y conocido-malo (`422`), pero deja pasar con `"robustness": "unvalidated"` ante ausencia/staleness/hash-mismatch (mismo degrade en el `ImportError` de `generator_routes.py:1677-1682`); NO es un espejo fail-closed completo del launcher**. Ver `docs/PASO6_ROBUSTNESS_PLAN.md` y `docs/STRATEGY_PROMOTION_WORKFLOW.md:295-322` (fuente de verdad de la política del Generator). | **✅ (pendiente menor: visual QA manual de `/robustness`)** |
| Paso 7 | Crear y probar estrategias | ⏳ (existen ~20 arquetipos YAML escritos a mano + ~7 fixtures reference/diagnostic; **ninguno validado con edge sostenido** vía Replay Nautilus — es lo que bloquea Paso 9/10) |
| Paso 8 | Motor de Ejecución (trading real) — carril `--real`/`--mainnet-exec` construido y **gateado OFF por defecto** (cadena de 5 gates fail-closed: 3 dentro de `assert_mainnet_safe` + 2 en el call site — confirm-token, dry_run; HTTP nunca arma mainnet). Reconciliación al reiniciar es **fail-closed**: cualquier posición persistida/ambigua al reiniciar mainnet ⇒ el carril **rehúsa armarse** (resume real mid-trade es follow-up de Paso 5). Requiere evidencia sostenida de testnet + arming manual del operador antes de operar con capital real. | **✅ construido, gateado** |
| Paso 9 | Paper Trading | 🟡 **carril** nativo construido (Phase 4 ✅, `nautilus_trade_fill`) · **milestone** ⏳ (sin estrategia validada que promover — depende de Paso 7) |
| Paso 10 | Producción capital real | 🟡 **carril** mainnet construido y hard-gated OFF (5 gates fail-closed, Paso 8) · **milestone** ⛔ BLOCKED por B5 (validación empírica testnet + arming manual) |
| Paso 11 | Dashboard avanzado + multi-bot | 🟡 (carril multi-nodo **backend** construido — `scripts/trading_supervisor.py` ~1073 líneas + tests, corre N nodos aislados por proceso con crash-isolation; **Dashboard avanzado frontend ⏳ no empezado**) |

**Datos descargados y cache (al 2026-07-18):** ✅ **hay data histórica y Cribado en disco.**
- **Descargado** (`scripts/download_history.py` + `download_funding_history.py`, rango **2026-01-01 → 2026-06-30**): `aggTrades/` 181 días (**5,7 GB**), `klines_1m/` 181 días, `funding_rate/funding_rates.json`, `oi_history/` **parcial** (solo ~últimos 30 días por la ventana de Binance — ver nota OI abajo). Descarga total ≈ **22 min** (aggTrades ≈17 min; el "estimado 54 GB/15 h" era pesimista — Data Vision sirve zips y el parquet comprime).
- **Cribado Nautilus cacheado** en `data/nautilus_indicator_cache/btcusdt_precise/`: **176 días = 2026-01-01 → 06-25, cero huecos, 3,4 GB.** Los últimos 5 días (Jun 26-30) quedaron sin cachear (stop externo del proceso a 94%; owner aceptó 176/181 antes que re-replayar ~7 h por 5 días). Re-keyeado al `code_hash` post-merge del feed L2 crudo/LayeringActor — sigue **válido sin rebuild** (el skip-guard por `code_hash` no lo invalida).
  > ⚠️ **CAVEAT — VWAP/`price_*` anual/semianual UNDER-SEEDED en TODO el cache.** Se construyó cuando `klines_1m` solo alcanzaba desde 2026-01-01 — los indicadores de lookback largo (VWAP anual/semianual, `price_*_annual`/`price_*_semiannual`) nunca tuvieron data pre-2026 y colapsan en warmup a lo largo de TODO el rango cacheado, no solo en el borde. Confiable para screening de depth/layering/order-flow/DOM/VWAP session-weekly (lo que hoy importa); **NO** confiar en estrategias que dependan de esas keys anual/semianual. `klines_1m` ya se profundizó a 2020-en-adelante, así que un rebuild HOY lo arreglaría — vale la pena solo si una estrategia concreta necesita esas keys.
- **Config que funciona en este VPS (64 GB / 20 cores) — la ÚNICA bit-exact que además TERMINA:** `build_cache_nautilus.py --from 2026-01-01 --to 2026-06-30 --chunk-days 200 --workers 1 --warmup-before-from 0` (un solo chunk contiguo, cold). ⚠️ **NO usar `--workers > 1`** (la `multiprocessing.Pool` fork-bombea acá) ni **`--chunk-days < 60`** (el warmup de 60 días cae en diciembre no-descargado → spam per-trade `fuera del periodo activo` que infla el log a ~50 MB/día). **Velocidad: ~10,7 min/día promedio** (volume-bound: ~7 min días calmos, ~45 min días de 170 MB como Feb 5) → **~31 h para 6 meses**. RSS worker acotado 2,5–4,2 GB. Detalle completo en `docs/NAUTILUS_BACKTESTER_USAGE.md` § "Native cache build for screening".
- **Extender el cache (ej. julio) es INCREMENTAL** — no hace falta re-cachear desde enero: el skip-guard por `code_hash` saltea los días ya hechos. Bajar el mes nuevo y correr `build_cache_nautilus.py --from <mes> --to <mes> --warmup-days 60 --workers 1 --verify-parity` (el `--verify-parity` es la red de seguridad de fidelidad). Solo se invalida TODO (rebuild completo) si cambia el `code_hash` (tocaste actores de `backend_nautilus/indicators/*`). El OI del mes nuevo SÍ se puede bajar bien si se hace dentro de los ~30 días.

> **OI histórico — límite de Binance:** el endpoint `/futures/data/openInterestHist` solo sirve los **últimos ~30 días**. El OI antes de feb-13 es **irrecuperable** (pasó la ventana). Solo se acumula hacia adelante (recording diario). Consecuencia: en caches que cubran enero/principio de febrero, los indicadores de OI (oi_squeeze, OI percentil, market mode TRANSITION por OI) quedan **under-seeded** — backtestear estrategias dependientes de OI en ventanas **feb-13 en adelante**. El build NO falla: en los periodos sin dato el OI **degrada a `None`/skip** (ya no fabrica un `0.0` imposible — un OI real nunca es cero) y emite un warning rate-limited; la paridad bit-exact del rango CON data queda intacta.

---

## Variables de Entorno (.env)

```
BINANCE_API_KEY=...
BINANCE_API_SECRET=...
SYMBOL=BTCUSDT
USE_TESTNET=false
BACKEND_HOST=0.0.0.0
BACKEND_PORT=8000
ANTHROPIC_API_KEY=...

# ── MAINNET execution (Paso 8, --real/--mainnet-exec — BUILT, HARD-GATED OFF ──
# WARNING: these are STRICTLY SEPARATE from TESTNET_*/BINANCE_FUTURES_TESTNET_*
# vars. No fallback exists between the two namespaces (enforced at the
# scripts/run_live_nautilus.py call site + a startup mis-provisioning guard).
# Enabling MAINNET_EXEC_ENABLED does NOT arm real orders by itself. It is one
# of 5 fail-closed gates in the canonical mainnet gate chain: 3 pure-config
# gates live INSIDE assert_mainnet_safe() (env=LIVE, MAINNET_EXEC_ENABLED=true,
# evidence artifact valid — check_mainnet_confirm_token is NOT one of them);
# the other 2 (confirm-token match via check_mainnet_confirm_token, dry_run
# default) are enforced at the runner call site in scripts/run_live_nautilus.py,
# not inside assert_mainnet_safe(). Defaults below guarantee zero orders.
# NEVER commit real values for BINANCE_API_KEY/SECRET or MAINNET_CONFIRM_TOKEN.
# See docs/STRATEGY_PROMOTION_WORKFLOW.md Step 5 and docs/NAUTILUS_STATUS.md
# §4.3 for the full arming runbook.
MAINNET_EXEC_ENABLED=false
MAINNET_EXEC_DRY_RUN=true
MAINNET_MAX_POSITION_USDT=100
MAINNET_MAX_DAILY_LOSS_USDT=25
MAINNET_MAX_LEVERAGE=3
MAINNET_USE_REDUCE_ONLY=true
MAINNET_EVIDENCE_PATH=logs/mainnet_evidence.json
MAINNET_MIN_TESTNET_SESSIONS=20
MAINNET_CONFIRM_TOKEN=
# BINANCE_API_KEY/BINANCE_API_SECRET above are reused for the mainnet client
# (read ONLY in the --real/--mainnet-exec branch, never falling back to
# BINANCE_FUTURES_TESTNET_*).

# ── Mainnet evidence recency (gate 3 hardening) ──
# Sessions in logs/mainnet_evidence.json only COUNT toward MAINNET_MIN_TESTNET_SESSIONS
# if their ended_at is within this many days (else ignored — an old evidence file
# can't satisfy the gate forever). Generate the file from real sessions with
# scripts/derive_mainnet_evidence.py (never hand-curate).
MAINNET_EVIDENCE_MAX_AGE_DAYS=30

# ── Live API auth (opt-in, default OFF) ──
# When set, the MUTATING live endpoints (/start /stop /flatten) require the caller
# to send this token (header X-RTB-Live-Token or Authorization: Bearer). Unset =
# no auth (backward-compat) — in that case the live API MUST stay bound to loopback.
RTB_LIVE_API_TOKEN=
```

> **DepthL2RawRecorder tuning — OJO: env de PROCESO, NO `.env`.** El recorder de L2
> crudo (diffs `@depth@100ms` + checkpoints del book) alimenta el backfill del
> Liquidity Heatmap y, a futuro, los fills book-aware de P1.3 (`nautilus_l2_fill`).
> **NO afecta la operativa live/paper/real** (esa come del WS en vivo). Su config
> tiene defaults **committeados** — `checkpoint_interval_s=5.0`, `retention_days=7`,
> `level_cap=0`, `max_gb=90.0` — así que **no hace falta setear nada**: el pull ya
> los trae. Para overridear, `backend/api/routes.py` los lee de `os.environ` (vars
> `DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S` `>0` float, `DEPTH_L2_RAW_RETENTION_DAYS` `>0`
> int, `DEPTH_L2_RAW_LEVEL_CAP` `>=0` int, `DEPTH_L2_RAW_MAX_GB` `>=0` float [0=off]).
> **El backend NO carga estas vars desde `.env`** (pydantic-settings solo puebla
> `Settings`, no `os.environ`) — para overridear hay que exportarlas en el entorno del
> proceso que lanza el supervisor (shell/systemd), no en el `.env`.
>
> **Purga de disco = por PESO, automática (no por fecha).** El recorder se
> auto-enforcea un **cap de tamaño** (`max_gb`, default 90 GB — bajo un presupuesto
> de ~100 GB con aire para el día en curso) desde su timer periódico (~1x/h): borra
> los **días más viejos** (diff/ + checkpoint/) hasta bajar del cap, protegiendo un
> **piso de 2 días** (nunca toca el día en escritura). Es más robusto que por fecha
> para un presupuesto fijo: se autoajusta a días volátiles (el diff se dispara). Con
> `max_gb=0` se desactiva. Endpoint manual: `DELETE /api/recorder/depth-l2-raw/enforce-size-cap?max_gb=X`.
> **OJO:** `retention_days` YA NO purga solo — el endpoint `DELETE .../clean` **exige**
> `?before=YYYY-MM-DD` (no acepta "sin fecha") y nada lo llama en loop; quedó como
> limpieza manual/ad-hoc por fecha. El mecanismo automático es el size-cap de arriba.
>
> Por qué 5.0 y no 1.0: el checkpoint es un PISO FIJO de disco (~70% del footprint
> medido a la cadencia vieja de 1s; a 5s ese peso cae ~5x) que solo actúa de semilla
> del reconstructor; los diffs @100ms llevan la señal. 5s
> recorta ese piso sin perder fidelidad — el book se reconstruye a 100ms igual; solo
> crece la ventana de recuperación tras un gap de secuencia (≤5s vs ≤1s). Ver
> `docs/DEPTH_AND_SUPERVISOR.md`.

> **Presupuestos de arranque del backend — TAMBIÉN env de PROCESO, NO `.env`.**
> `BACKEND_STARTUP_WAIT_S` (default 90) acota la espera de un restart de régimen y
> `BACKEND_COLD_START_WAIT_S` (default 120) la del arranque inicial. Misma convención que
> los `DEPTH_L2_RAW_*` de arriba: `scripts/supervisor.py` los lee de `os.environ`, así que
> **el `.env` NO los aplica** — hay que exportarlos en el entorno del proceso que lanza el
> supervisor. Ambos tienen piso de 10s, y el cold se clampea hacia arriba si un override lo
> deja por debajo del de régimen. **Todo** arranque del backend re-siembra indicadores
> (`initialize()` → `_load_klines_history()`, sin guard de "ya sembré"): no existe un restart
> "liviano". Ver `docs/DEPTH_AND_SUPERVISOR.md` (invariante I-12).

> **Nota honesta (Paso 8 hardening):** el kill-switch de daily-loss usa como baseline
> el `--capital` que le pasás (ledger interno), NO el equity REAL del venue. El
> `account_status` del cockpit SÍ muestra el balance real del venue (`source: "venue"`)
> post-connect, pero anclar el kill-switch al equity real requiere re-seed post-`node.run()`
> + leer `current_equity` real — es follow-up validable sólo contra sesiones testnet reales
> (misma categoría que la reconciliación real mid-trade).

## Constantes Clave (`backend/config.py`)

```python
TIMEFRAMES = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}
DOM_GROUP_SIZE = 250              # Default de agrupación DOM cada $250 (el frontend puede cambiarla)
AGGRESSIVE_THRESHOLD_WHALE = 0.1   # BTC (whale)
AGGRESSIVE_THRESHOLD_LARGE = 0.01  # BTC (large)
OI_POLL_INTERVAL = 60
MAX_AGGRESSIVE_ORDERS = 500
WS_RECONNECT_DELAY = 5
WS_MAX_RECONNECT_DELAY = 60
DEPTH_INDICATOR_THROTTLE_S = 0.5

DELTA_ACCUM_BARS_BY_TF = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}
DELTA_ACCUM_LABEL_BY_TF = {"5m": "8h", "15m": "16h", "1h": "1d", "4h": "7d", "1D": "1m"}

INDICATOR_SCHEDULER_INTERVAL_S = 2.0  # ciclo de cómputo del IndicatorScheduler
```

Para el **mapa de horizonte unificado** y la regla de diseño (CVD, Delta, futuros indicadores acumulativos), ver [`manual/INDICATOR_MODULES_3X.md`](manual/INDICATOR_MODULES_3X.md).

---

## Convenciones de Código

### Backend (Python)
- Todo `async`/`await`. Typing hints en funciones y métodos. Docstrings breves en español.
- Logging informativo pero NO excesivo (no loguear cada trade individual).
- Manejar gracefully: desconexiones, datos malformados, timeouts, división por cero.
- Floats de Binance llegan como `string` → convertir a `float`.
- Buffers con `deque(maxlen=...)` para limitar memoria.
- Módulos importables y testeables de forma independiente.

### Frontend (React)
- Componentes funcionales con hooks.
- Selectores específicos: `const price = useStore(s => s.price)` (no suscribirse a todo el store).
- Throttle visual: ≤ 4 re-renders/segundo.
- Si WS desconectado → datos con opacity reducida (stale).

### Formato Numérico
**Siempre formato europeo/latino:** punto miles, coma decimal.
Ejemplos: `$95.432,50` · `1.234,5678 BTC` · `+0,45%`.

### Estética y Estilo Frontend
Tema dark trading. Paleta de colores semánticos y por timeframe documentada en [`docs/FRONTEND_STYLE_GUIDE.md`](docs/FRONTEND_STYLE_GUIDE.md). **Es OBLIGATORIO** usar los colores por timeframe en cualquier componente que muestre data por TF.

---

## Tests

```bash
# Tests del backend (scope default de pytest.ini)
pytest

# Tests del LLM Generator (carpeta tests/ raíz, FUERA del scope default)
pytest tests

# Tests del frontend (Vitest + Testing Library)
cd frontend && npm test          # run-once
cd frontend && npm run test:watch # watch mode (re-corre al cambiar)
```

**OJO:** `pytest.ini` tiene `testpaths = backend/tests`. La carpeta `tests/` raíz contiene tests del LLM Generator y NO se ejecuta con `pytest` solo — hay que pasarle el path explícito (`pytest tests`). Si modificás algo del LLM Generator, correr ambos.

**Tests del frontend:** archivos `*.test.jsx`/`*.test.js`/`*.test.ts`/`*.test.tsx` junto a sus componentes en `frontend/src/`. Setup global en `frontend/src/test/setup.js`. Hoy hay **~72 archivos de test** cubriendo components, hooks, stores, utils, config y pages; agregar nuevos siguiendo el mismo patrón cuando se toque UI compleja.

---

## Patrones para Tareas Comunes

### Agregar un indicador nuevo
> **Dos motores:** los pasos de abajo son del motor **Legacy** (`backend/indicators/`). Para que un indicador esté disponible en el **backtest/live Nautilus** (canónico) hay que portarlo como **actor** en `backend_nautilus/indicators/{general|orderflow|technical|depth}/` y registrarlo en `backend_nautilus/registry/`. Nautilus SÍ tiene `depth/` para DOM/WALLS/STACKING/EXHAUSTION (SCREENING-only) — el resto del Módulo 3.2 (pulling/spoofing/layering) sigue sin portar.

1. Crear el calculador en `backend/indicators/{general|orderflow|depth}/<nombre>.py`.
2. Registrarlo en el `module.py` del módulo correspondiente (instanciación + wiring de callbacks).
3. Publicar valores via `IndicatorRegistry.set()` con keys consistentes (sufijo `_{tf}` si es por timeframe).
4. Si es acumulativo por TF, **REUTILIZAR** el mapa de horizonte unificado (ver `manual/INDICATOR_MODULES_3X.md`).
5. Si requiere seed histórico, implementarlo en `module.initialize()` siguiendo el patrón de `OrderFlowModule._seed_delta_from_klines()` o `GeneralModule._seed_volume_trade_analyzers()`.
6. Exponer via WS en `backend/api/ws_server.py` si va al frontend.
7. Agregar al catálogo del LLM Generator si debe ser usable en estrategias YAML.

### Agregar una estrategia YAML
1. Crearla en `backend/signals/strategies/<nombre>.yaml`.
2. Estructura v2.0: `required_conditions` (AND) + `optional_conditions` (N de M) + `position_size` + `exit_config`.
3. Validar contra reglas R01-R08 + RA01 (ver `docs/LLM_GENERATOR.md`).
4. Para indicadores con sufijo `_{tf}` (ej: trapped), usar `indicator: "trapped_longs_active"` con `timeframe: "4h"` — el resolver concatena.
5. Probar con Nautilus: Cribado para ver si genera señales, luego un fresh Replay Nautilus en ventana corta para el PnL real (`scripts/run_backtest_nautilus.py`).

### Debuggear el supervisor
- `python scripts/supervisor.py status` — estado supervisor + backend + frontend + recorder
- `python scripts/supervisor.py log --lines 100` — últimas 100 líneas
- `logs/supervisor.log`, `logs/backend.log`, `logs/frontend.log`
- Si el backend crashea con HFRecorder activo, se pierde el buffer en memoria (máx 1h de datos).

### IndicatorScheduler — desacoplamiento de cómputo
Event loop solo acumula datos crudos en buffers O(1). Cada `INDICATOR_SCHEDULER_INTERVAL_S` (2s default), un thread pool calcula todos los indicadores, evalúa Signal Engine y produce un snapshot pre-serializado. Ciclo típico ~100-150ms. Métricas: `GET /api/scheduler/stats`.

---

## Sistema de Convergencia (Motor de Señales)

Estrategias YAML v2.0 — referencia completa línea por línea en [`manual/MANUAL_YAML.md`](manual/MANUAL_YAML.md). Ejemplos reales en `backend/signals/strategies/*.yaml`.

**Principios clave:**
- **Required conditions (AND):** TODAS deben cumplirse. Indicadores core que definen la tesis.
- **Optional conditions (N de M):** al menos `min_required` de M opcionales. Suman confianza.
- **Convergence Score:** total cumplido (required + optional). Determina sizing.
- **Position Sizing:** `min(max_pct, base_pct + (cumplidas - min_required) * per_extra_optional)`.
- **Market Mode:** filtro macro (TRENDING_BULLISH, TRENDING_BEARISH, RANGE, TRANSITION).
  - Tendencial: HH+HL o LH+LL en 4H → convergencia a favor.
  - Rango: precio entre VAH-VAL → solo extremos.
  - Transición: OI Squeeze / divergencia CVD → mayor convergencia requerida.
- **exit_config:** trailing por estructura (VPOC/VWAP), TP1 cierra parcial, `context_invalidation: true` siempre activo como red de seguridad macro en estrategias YAML escritas a mano. En estrategias generadas por el LLM Generator, `context_invalidation` sigue la política tri-state (`allow`/`optional`/`deny`) del run (default `deny` — ver `docs/LLM_GENERATOR.md` § "Resuelto: Enforcement de context_invalidation/exit_on_exhaustion en el prompt").

Para indicadores con sufijo `_{tf}` (ej: trapped, delta_accum), usar `indicator: "trapped_longs_active"` con `timeframe: "4h"` — el resolver concatena a `trapped_longs_active_4h`.

---

## Comandos Útiles

```bash
# Supervisor 24/7
python scripts/supervisor.py start              # foreground
python scripts/supervisor.py start --daemon     # background (Windows)
python scripts/supervisor.py status
python scripts/supervisor.py log --lines 100
python scripts/supervisor.py stop               # flush recorder + kill todo

# Backend manual
python -m uvicorn backend.main:app --app-dir <ROOT_DIR_ABSOLUTE> --host 0.0.0.0 --port 8000 --reload

# `<ROOT_DIR_ABSOLUTE>` debe ser la ruta absoluta local del repo; el trust gate
# del supervisor no acepta `--app-dir .`.

# Frontend manual
cd frontend && npm install && npm run dev

# Datos históricos
python scripts/download_history.py --from 2025-01-01 --to 2025-03-01 --mode fast
python scripts/download_history.py --from 2025-01-01 --to 2025-03-01 --mode precise

# ───── BACKTEST NAUTILUS (CANÓNICO — todo desarrollo nuevo) ─────
# REQUIERE .venv-nautilus (nautilus_trader instalado). Único modo de --mode: precise.
# Replay Nautilus (FIEL a paper/real, fills SimulatedExchange) — default, sin flags de cache:
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy momentum_long --from 2026-03-01 --to 2026-03-31 \
    --capital 1000 --leverage 5 --verbose
# Cribado (cache, rápido, SOLO señales — NUNCA confiar PnL/WR):
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py --strategy momentum_long \
    --from 2026-03-01 --to 2026-03-31 --use-nautilus-cache
# Construir el cache de Cribado:
python scripts/build_cache_nautilus.py --from 2026-01-01 --to 2026-06-30
# --execution-mode: nautilus_trade_fill (default/canónico) | compat_fixed_slippage (baseline) | nautilus_l2_fill
# Referencia completa + ladder de modos: docs/NAUTILUS_BACKTESTER_USAGE.md

# ───── BACKTEST LEGACY (EN RETIRO — NO para estrategias nuevas) ─────
# Solo para referencia histórica / componentes legacy. fast=klines aprox · precise/full=aggTrades.
python scripts/run_backtest.py --strategy momentum_long --from 2025-01-01 --to 2025-03-01 --mode precise

# Indicator Stream Cache LEGACY (motor viejo; el cache Nautilus es build_cache_nautilus.py de arriba)
# RETIRADO (3.8b): `scripts/build_cache_incremental.py` y `POST /api/cache/build` ya NO existen.
# El único camino que queda para producir cache legacy es el side-effect de un backtest legacy:
python scripts/run_backtest.py --strategy X --from D1 --to D2 --mode precise \
    --build-cache-dir data/indicator_cache/btcusdt_precise/

# DepthHFRecorder
python scripts/depth_recorder_cli.py start
python scripts/depth_recorder_cli.py status
python scripts/depth_recorder_cli.py clean --before 2025-03-15
```

---

## Backtester — Modos (motor Nautilus, canónico)

El motor Nautilus es **UN solo motor** con **3 modos** (ver "Terminología canónica de backtesting"):

| Modo | Qué hace | Cómo se invoca | Fidelidad |
|------|----------|----------------|-----------|
| **Cribado (cache)** | Filtro rápido desde snapshots 5m. SOLO "¿genera señales?" | `--use-nautilus-cache` | ❌ aproximado — NUNCA PnL/WR |
| **Replay compat** | Ticks→indicadores; fills con `TradeSimulator` | `--execution-mode compat_fixed_slippage` | ⚠️ baseline/debug |
| **Replay Nautilus** | Ticks→indicadores; fills del `SimulatedExchange` | default (`nautilus_trade_fill`) | ✅ fiel a paper/real |

**Ladder:** Cribado (filtrar candidatos) → Replay Nautilus (validar PnL de finalistas) → paper → real.

> **Modos legacy `fast`/`precise`/`full`** (motor `backend/`, `run_backtest.py`) están **en retiro**. No usar para estrategias nuevas. Solo referencia histórica / componentes legacy.

**Logs en backtest:** `signal=HOLD` → DEBUG (silencioso). `signal=LONG/SHORT` → INFO. Live mode → INFO siempre.

---

## Indicator Stream Cache — LEGACY (motor `backend/`) — SUBSISTEMA MUERTO

> 🪦 **Leé esto antes que nada: este cache no lo consume NADIE.** No es "el cache
> del motor viejo, por si acaso" — es un subsistema sin productor dedicado y sin
> lector vivo. Está documentado acá para que nadie lo resucite por accidente
> creyendo que hace algo.
>
> - **Sin lector.** El resolver que lo consumía (`GeneratorEngine._resolve_cache_dir`
>   / `_cache_covers_range`) fue **retirado como dead code**; el campo `cache_dir`
>   de `backend/generator/models.py` quedó huérfano y su propio docstring lo dice:
>   *"ningún componente vivo lo consume hoy"*. `replay_strategy_from_cache` solo
>   tiene como callers `scripts/profile_cache_replay.py` y dos tests.
> - **Sin builder dedicado (RETIRO 3.8b).** `scripts/build_cache_incremental.py` y
>   `POST /api/cache/build` **ya no existen**. El frontend hacía rato que solo
>   llamaba a `POST /api/cache/build-nautilus`.
>
> **El cache que importa es el Cribado Nautilus** (`build_cache_nautilus.py`, ver
> "Comandos Útiles" y `docs/NAUTILUS_BACKTESTER_USAGE.md`). Si estás buscando
> "el cache", es ese.

### Qué quedó vivo, y con qué degradaciones

| Pieza | Estado |
|---|---|
| `GET /api/cache/status` | Lectura de cobertura. Cuenta días **por nombre de archivo**, sin abrir el contenido: no valida modo ni frescura. |
| `scripts/run_backtest.py --build-cache-dir <dir>` | **Único** productor restante. Usa `DailyCacheBuilder` (NO `CacheBuilder` — son clases distintas, sin herencia). |
| `backend/backtest/indicator_cache.py::DailyCacheBuilder` | La clase que escribe un archivo por día UTC. |
| `CacheBuilder` (archivo único) | Solo lo usa `--build-cache <PATH>` y los tests de fidelidad. |

> ⚠️ **El productor que queda es PEOR que el builder retirado. Dos degradaciones
> reales, ninguna de las cuales avisa:**
>
> 1. **Sin warmup.** El builder borrado replayaba días previos SIN escribirlos
>    (`DailyCacheBuilder(min_save_day=...)`), así que hasta el primer día del chunk
>    salía con los indicators cross-day ya calientes. `run_backtest.py` **nunca
>    pasa `min_save_day`** y no expone flag de warmup: los primeros días del rango
>    se escriben **en frío** (`vwap_weekly`, `volume_15m_percentile` sin sembrar) y
>    en disco son **indistinguibles** de un día bien sembrado. Si querés días
>    calientes, arrancá el backtest **antes** del rango que te interesa y descartá
>    los primeros a mano.
> 2. **Sin idempotencia — sobrescribe.** El builder borrado salteaba los días ya
>    construidos. `DailyCacheBuilder._flush_current_day` escribe
>    **incondicionalmente**, sin chequear si el archivo existe. Re-correr un rango
>    que solapa con cache existente **pisa días bien sembrados con días fríos**, y
>    re-replaya todo el rango (no solo lo que falta).
>
> El guard de `--mode precise` (que antes vivía en el endpoint borrado, como
> HTTP 400) fue **mudado a `run_backtest.py`**: construir cache legacy con
> `--mode fast` aborta con exit 2. Sin ese guard, snapshots aproximados desde
> klines terminaban en el directorio `precise` y el reader —que solo valida
> `version`— los aceptaba, mezclando tiers de fidelidad en silencio.

### Propiedades del formato (para lo que ya haya en disco)

- Un archivo por día UTC: `data/indicator_cache/btcusdt_precise/YYYY-MM-DD.pkl.gz`. Vive hasta que lo borres.
- **Cross-day importa (CRÍTICO):** los indicators acumulan history entre días. Un cache construido día-por-día de forma independiente rompe fidelidad en silencio; por eso el único modo aceptable de producirlo es un replay **continuo** sobre el rango.
- Tamaño: ~3-7 MB/día. 6 meses → ~900 MB.
- **Queda inválido** si tocás `backend/indicators/*` (el `code_hash` deja de matchear y emite warning). Cambiar YAMLs, capital, leverage, fees o reiniciar el supervisor **no** lo invalidan.

### Limitaciones

- **Solo modo `precise`** (ahora enforced en `run_backtest.py`).
- **Solo BTCUSDT** (multi-symbol no implementado).

### Documentación completa

Detalles de arquitectura, APIs Python (Capa 1/2/3), tests de fidelity y troubleshooting en [`docs/archive/INDICATOR_CACHE.md`](docs/archive/INDICATOR_CACHE.md) (ARCHIVADO — legacy).

---

## Limitaciones Conocidas

- **Nautilus (canónico) corre el Módulo 3.2 Depth PARCIALMENTE** — DOM/WALLS/STACKING/EXHAUSTION (bucketed $100) y, desde el piloto del feed L2 crudo, LAYERING están portados (SCREENING-only, Cribado; nunca VALIDATED/paper/real hasta P1.3 fills book-aware), además de 3.0 General + 3.1 OrderFlow + 3.3 Technical (27 actores canónicos). Pulling/Spoofing/Flipping/LTHT/absorption_passive siguen SIN portar — las estrategias que dependan de esos detectores no tienen esos datos en backtest/live Nautilus. El feed L2 crudo que los desbloquea ya existe; falta re-autoría por-detector (deuda de largo plazo, ver `docs/BACKTEST_INDICATOR_TIERS.md` y `docs/NAUTILUS_L2_DEPTH_FEED_DESIGN_SPIKE.md`).
- **Cribado (cache Nautilus):** solo modo `precise`, solo BTCUSDT, y su PnL/WR no es confiable (usar solo para señales).
- **Funding de perps modelado por defecto — v1 bar-close accrual, SOLO carril native (`nautilus_trade_fill`).** `_accrue_funding` (en `YAMLSignalStrategy.on_bar`, DESPUÉS del exit loop y ANTES de `_check_liquidation`) detecta cruces del grid de 8h (00:00/08:00/16:00 UTC) y acredita `accrued_funding` sobre quien tenga la posición (open trade / stash / stamp intrabar — discriminador estructural, nunca reason strings) usando `bar.close` como proxy de mark-price (mismo proxy documentado del halt de liquidación) y la cantidad LIVE (`remaining_quantity` si hay partial, nunca `entry_quantity` durante un TP1 diferido). Se foldea a `pnl_net`/equity SOLO al cierre terminal (close normal, liquidación, o EOD-open vía `unscored_open_funding` en `reconcile_three_way`) — nunca muta equity mid-hold. Tabla `data/btcusdt/funding_rate/funding_rates.json` (gitignored, fetch manual con `scripts/download_funding_history.py --from 2025-01-01`); sin tabla provista → fail-soft INFO, `funding_modeled: false` (nunca CRITICAL — es el estado esperado en un clone fresco). `pnl_gross` se mantiene price-only (funding se resta de vuelta); métrica `total_funding` cruza contra el contador de estrategia. Carriles compat (`TradeSimulator`) y live/paper/real **NO modelan funding** (el venue real sí lo cobra en paper/testnet/real — esto es solo backtest). Flag `--no-funding-settlement` (rollback/debug, default ON cuando hay tabla). Ver `openspec/changes/archive/2026-07-12-nautilus-funding-settlement/design.md`, `docs/NAUTILUS_BACKTESTER_USAGE.md`.
- **Liquidation halt por maintenance-margin — v1 bar-close, SOLO carril native (`nautilus_trade_fill`).** `YAMLSignalStrategy.on_bar` (5m) fuerza el close al precio de liquidación cross-margin cuando, DESPUÉS del exit loop SL/TP/condition, la posición sigue abierta y el peor precio del bar (`bar.low`/`bar.high`, proxy documentado de mark-price — no hay serie mark en el backtester) cruzó `liq` (`backend_nautilus/backtest/margin_tiers.py` + tabla MMR versionada en `backend_nautilus/backtest/data/`). Es **best-effort conservador**, NO una reescritura intrabar del `SimulatedExchange` (fast-follow diferido) — dos casos residuales de ordering intrabar (TP-escape, dip de la vela de entrada) quedan sin resolver por diseño y se disclosan via el contador `breach_but_escaped` (metric-only, no toca ledger/equity), nunca silenciados. Señal evento-based `liquidation_halts` (NO reusa el flag de depleción `liquidated` — una liquidación cross deja equity residual > 0). Carril compat (`TradeSimulator`) sin halt (fast-follow separado). Flag `--no-liquidation-halt` (rollback/debug, default ON). **PENDIENTE: verificar la tabla MMR seed contra el schedule LIVE de Binance USDT-M antes de confiar resultados con leverage alto o notional grande** (ver `openspec/changes/archive/2026-07-12-nautilus-liquidation-halt/design.md`, `docs/NAUTILUS_BACKTESTER_USAGE.md`).
- **Slippage/haircut de fills — modelo FLAT por leg, mismo `slippage_pct` para todo `exit_reason` (fidelity gap conocido, BLOQUEADO en data real).** El haircut de ejecución (`backend_nautilus/backtest/metrics.py`, `execution_haircut`) aplica un `slip_frac` uniforme por leg de salida **sin importar el `exit_reason`**: un `stop_loss` market-triggered (que persigue precio y es gap-through prone en mercados rápidos) se costea IDÉNTICO a un `take_profit_1/2` LIMIT pasivo (que además fillea optimista 100%-on-touch sin modelo de cola). Consecuencia: **infravalora las estrategias SL-heavy** relativo a las TP-heavy. Tanto el fix (tabla de bps por `exit_reason` derivada del adverse-p95 medido, con SL/stop-market cargando el peor bps del grupo) como el propio default flat (`--slippage-pct`, 2 bps roundtrip) están **BLOQUEADOS en data de fills reales (N=0)** — no se inventan números: calibrar desde `scripts/compare_fills_vs_backtest.py` cuando haya sesiones paper/testnet reales. Ver el docstring `M4 (fill-fidelity R2)` / `R4` en `backend_nautilus/backtest/metrics.py`.
- **Campaign Governance Layer (`backend_nautilus/campaign/`)** — capa aditiva de gobierno de campañas (brief del owner → YAML minteado → escalera de gates de solo-lectura → reporte fail-closed), nadie más la importa. Máquina de 18 estados con CAS + log append-only, gates de solo-lectura que parsean artefactos ya producidos por los CLIs existentes (nunca corren backtests por su cuenta salvo el `driver`), y `reporting.py` que se **rehúsa a renderizar** (`ReportIntegrityError`) si la evidencia persistida se contradice a sí misma. **`SENSITIVITY_PASSED` ya está calibrado (Phase 7)**: DSR es el ÚNICO criterio de gating de `SensitivityGate` (`SensitivityThresholds.dsr_min`, sin default — sigue exigiendo declaración explícita del caller, fail-closed con `ThresholdsNotConfigured` si falta), alineado con `DSR_MIN=0.6` de `frontend/src/utils/robustnessVerdict.ts::verdict()` — la política que el owner ya calibró y shippeó para el mismo propósito (Paso 6 Robustness UI, tras el root fix H4 que sacó PBO del veredicto). Un test dedicado (`backend_nautilus/tests/test_campaign_sensitivity_dsr_threshold.py`) parsea el fuente TS y falla si algún día diverge. Bootstrap CI/Monte Carlo p-value/PBO quedaron como diagnósticos-solo-lectura en `GateResult.details` (nunca gatean): PBO es `single_config_diagnostic` (`stats/pbo.py`, no apto para gating), el bootstrap CI es anti-conservador (`stats/bootstrap.py` G3, resampling i.i.d. destruye autocorrelación), y el Monte Carlo p-value permuta orden no valores (`stats/montecarlo.py`, Sharpe invariante al orden). **`PAPER_PASSED` ya está implementado (Phase 9, Task 9.2; endurecido en judgment day round 1)**: `PaperParityGate` hace cumplir la paridad ESTRUCTURAL que `docs/STRATEGY_PROMOTION_WORKFLOW.md` § "Replay the capture (paper/replay parity gate)" ya define — `trade_count`/dirección/`exit_reason` EXACTOS trade-por-trade entre `logs/sessions/<id>/snapshot.json` (la sesión en vivo capturada, FILTRADA a trades `status=="CLOSED"` — excluye la fila `OPEN` de una sesión que corta con posición abierta y las filas `ABANDONED_ON_RESTART`, ambas rutinarias y nunca comparables contra un replay continuo) y un Replay Nautilus fresco sobre la misma captura (exige `result_class=="VALIDATED"`, nunca un replay `compat_fixed_slippage`/`COMPAT` — baseline/debug), ventana de bar ±1 tolerancia, PnL/timestamps de tick NUNCA comparados (jitter de WS no determinístico) — reusa, sin forkear, el comparador de PRODUCCIÓN `backend_nautilus/campaign/gates/bar_window.py` (movido ahí desde `test_paper_parity.py`, que ahora importa desde ese módulo en vez de definir su propia copia — el gate ya no depende de pytest en runtime). Cero trades CLOSED en ambos lados, un `trade_history` en vivo truncado por el cap de 2000 (`_PublisherThread._MAX_TRADE_HISTORY`), una sesión todavía `status != "offline"` (captura a mitad de sesión), o una ventana de replay (`date_from`/`date_to`) que no cubre las fechas reales operadas en vivo → `INCONCLUSIVE`, nunca `PASS` ni `FAIL` ciego. Content-bind incondicional solo del lado REPLAY (`metrics.json`); el lado en vivo (`snapshot.json`) no estampa `strategy_yaml_sha256` hoy — gap disclosed, no inventado, y **NO cosmético**: un `snapshot.json` escrito a mano (cualquier archivo con la forma correcta, no producido por una corrida real de `_PublisherThread._build_snapshot`) HOY puede satisfacer este gate, porque el lado en vivo nunca se content-bindea. Extender `_build_snapshot` para estampar `strategy_yaml_sha256` es un PRERREQUISITO para confiar en un veredicto `PAPER_PASSED`, no una mejora futura opcional. **Consecuencia operativa (judgment day round 2, Finding E)**: el campo `status` por-trade del lado en vivo es NUEVO en esta rama — cualquier `snapshot.json` producido ANTES de esta implementación no tiene `status` en su `trade_history`, así que el filtro `CLOSED` lo deja vacío y el gate devuelve `INCONCLUSIVE`. **Sesiones paper históricas (previas a esta rama) NUNCA pueden servir de evidencia `PAPER_PASSED` — hace falta correr una sesión fresca.** Es la dirección fail-closed correcta (nunca un `PASS`/`FAIL` falso), pero puede parecer un bug a quien lo pise sin saberlo. **`TESTNET_PASSED` sigue fail-closed (`GateContractNotDefined`), pero la razón real ya no es "sin auditar" (Task 9.3)**: la señal automatizada promotion-blocking (`nautilus-testnet-smoke-gate`) es REPO-LEVEL (prueba wiring seguro bajo dry-run forzado, nunca el lifecycle real de un candidato), y el único artefacto con sesiones testnet reales (`logs/mainnet_evidence.json`) tiene schema verificado SIN campo `strategy` — no hay forma de bindearlo a un candidato/YAML minteado sin inventar un contrato. **`min_trades` (Task 9.1)**: `StrategyBrief.min_trades` (sección 6 del brief del owner) se valida fail-closed (entero positivo) y se persiste en `campaigns.brief_json`; `CampaignDriver._resolve_min_trades()` lo hace cumplir SOLO en `REPLAY_PASSED` (`ReplayGate`, contra `metrics.json["total_trades"]`, el único campo real donde ese umbral es conocible hoy) — un run con menos trades que el mínimo declarado downgradea un would-be PASS a FAIL. La API de lectura (`GET /api/campaigns/...`) nunca muta estado, arma nada, ni gasta la mirada OOS — no hay endpoint de escritura en este slice. **Corrección, judgment day round de fix (Finding A, BLOCKER/CRITICAL):** "ni gasta la mirada" es cierto pero incompleto — antes de este fix la API SÍ *revelaba* `oos_from`/`oos_to` por HTTP sin gastar la mirada (sin insertar fila en `campaign_oos_looks`), derrotando la garantía de "ningún accessor sin `store.reveal_oos_window` puede devolver las fechas". Ahora tampoco las **revela**: `list_campaigns`/`get_campaign_full` no proyectan esas columnas, y `run-report` sirve solo `oos_status` (`"reserved"`/`"revealed"`/`"consumed"`), nunca las fechas — `store.reveal_oos_window` sigue siendo el único camino, y el único que deja rastro. Ver `openspec/changes/campaign-governance-layer/design.md` (se archivará tras `sdd-verify`).
- (Legacy) Modo `full` requiere data del DepthHFRecorder; modos `fast`/`precise` legacy no activan 3.2; `fast` aproxima Order Flow.
- Binance puede desconectar WS cada 24h → reconexión automática.
- OI REST tiene rate limit → no bajar de 60s.
- Si backend crashea con HFRecorder activo, se pierde buffer en memoria (máx 1h).
- Durante reconexión WS (5-60s), triggers que dependen del stream se deshabilitan via `FreshnessTracker`.

---

## Documentación del Proyecto

Hay **dos capas** de documentación. Antes de trabajar en algo, leé la fuente correcta.

### `manual/` — Manual técnico exhaustivo

Documentación profunda y completa del sistema. Cuando necesites entender CÓMO funciona algo de punta a punta, andá acá.

| Archivo | Líneas | Cuándo leerlo |
|---------|--------|---------------|
| [`manual/INDICATOR_MODULES_3X.md`](manual/INDICATOR_MODULES_3X.md) | 4901 | Trabajar en CUALQUIER indicador de los Módulos 3.0/3.1/3.2. Es la referencia técnica completa. (Lógica de los cálculos; para portar a Nautilus, ver actores en `backend_nautilus/indicators/`.) |
| [`manual/ENTRY_DESIGN.md`](manual/ENTRY_DESIGN.md) | 986 | Entender el motor de señales de extremo a extremo: flujo, capas, evaluación, salidas, sizing |
| [`manual/MANUAL_YAML.md`](manual/MANUAL_YAML.md) | 1332 | Escribir/depurar un YAML de estrategia. Referencia línea por línea de cada campo |
| [`manual/GENERATOR.md`](manual/GENERATOR.md) | 738 | Manual completo del StrategyGenerator (modos AUTO/MANUAL) |

### `docs/` — Docs operativas por módulo

Documentación más corta y específica, orientada a tareas puntuales.

**Motor Nautilus (canónico) — leer ANTES de tocar backtest/live:**

| Archivo | Cuándo leerlo |
|---------|---------------|
| [`docs/NAUTILUS_BACKTESTER_USAGE.md`](docs/NAUTILUS_BACKTESTER_USAGE.md) | **Operar el backtester Nautilus**: CLI, API/UI, cache modes (Cribado), benchmark de screening, verificación de paridad. Fuente operativa #1 |
| [`docs/NAUTILUS_STATUS.md`](docs/NAUTILUS_STATUS.md) | **Estado real de la migración**: matriz de componentes, roadmap por fases, fidelity gates, criterios de "migration complete". Fuente de verdad única (fusiona los 3 viejos status docs) |
| [`docs/STRATEGY_PROMOTION_WORKFLOW.md`](docs/STRATEGY_PROMOTION_WORKFLOW.md) | Ladder de promoción: backtest → Cribado → paper → testnet → real. Gates y blockers de cada paso |
| [`docs/MODULO_3_3_TECHNICAL_INDICATORS.md`](docs/MODULO_3_3_TECHNICAL_INDICATORS.md) | Módulo 3.3 — 150 indicadores técnicos nativos de Nautilus (`TechnicalIndicatorsActor`, 30 keys × 5 TFs) |
| [`docs/DEPRECATION_BACKEND_OLD.md`](docs/DEPRECATION_BACKEND_OLD.md) | Qué del motor Legacy (`backend/`) sigue vivo y qué está en retiro |

**Módulos / frontend / LLM:**

| Archivo | Cuándo leerlo |
|---------|---------------|
| [`docs/FRONTEND_STYLE_GUIDE.md`](docs/FRONTEND_STYLE_GUIDE.md) | Cualquier componente UI: paleta de colores, layout TradingPage (5 columnas), reglas responsive |
| [`docs/DOM_FOOTPRINT.md`](docs/DOM_FOOTPRINT.md) | DOM Footprint: backend (DOMProcessor), frontend (DomTable), payload y agrupación |
| [`docs/DOM_PANEL.md`](docs/DOM_PANEL.md) | Panel inferior de la columna 3: tabs Passive Levels (z-score MAD, presets, 8 keys del registry) + OB Changes (net change por bucket, gap trimming, dual-recorder detection) + **Liquidity Heatmap** (canvas precio×tiempo + backfill L2 histórico). Algoritmos, endpoints REST, frontend, checklist visual |
| [`docs/DEPTH_AND_SUPERVISOR.md`](docs/DEPTH_AND_SUPERVISOR.md) | DepthRecorders, Supervisor 24/7, CLI, endpoints, **detección de orphan uvicorn**, **Invariantes (test-backed) del Data Safety Contract (I-1..I-11)** |
| [`docs/SIGNAL_ENGINE.md`](docs/SIGNAL_ENGINE.md) | FreshnessTracker, ExitManager, flujo `evaluate()`, integración backtesting |
| [`docs/BACKTEST_INDICATOR_TIERS.md`](docs/BACKTEST_INDICATOR_TIERS.md) | **Qué indicadores podés usar en YAMLs HOY**: `liq_*` está portado a Nautilus (145 keys) pero depende de forceOrder grabado; sin data publica `None`; `dom_*`/WALLS/STACKING/EXHAUSTION (Depth 3.2) portados pero SCREENING-only; resto de 3.2 (pulling/spoofing/layering) sigue como deuda técnica. Cómo regenerar la cobertura empírica |
| [`docs/archive/INDICATOR_CACHE.md`](docs/archive/INDICATOR_CACHE.md) | **(ARCHIVADO — legacy)** Indicator Stream Cache del motor `backend/` (Capa 1/2/3). El cache canónico para hunt de edge es el **Cribado Nautilus** → ver `docs/NAUTILUS_BACKTESTER_USAGE.md` |
| [`docs/PLAYWRIGHT_VISUAL_TESTING.md`](docs/PLAYWRIGHT_VISUAL_TESTING.md) | Testing visual del frontend Nautilus con Playwright |
| [`docs/AI_MODULE.md`](docs/AI_MODULE.md) | AI Analysis Engine: arquitectura, endpoints, protocolo de 5 pasos, **horizonte swing** (banda de ruido del DOM, pisos de peso, muros persistentes 168h) |
| [`docs/SETUP_PROBABILITY_ENGINE.md`](docs/SETUP_PROBABILITY_ENGINE.md) | **Guía completa del Setup Probability Engine** (estudios A-F, cálculo P̂/N/CI Wilson, probabilidad dinámica/secuencial, lectura de la UI, uso práctico) — books de probabilidad condicional solo-investigación, aislado del Motor de Señales; NUNCA alimenta señales/bots |
| [`docs/LLM_GENERATOR.md`](docs/LLM_GENERATOR.md) | LLM Generator v2: pipeline semántico, arquetipos, catálogos, validación R01-R08+RA01, CLI |
| [`docs/LLM_MAINTENANCE.md`](docs/LLM_MAINTENANCE.md) | Mantenimiento del LLM Generator |
| [`docs/ORDER_FLOW_SNAPSHOT.md`](docs/ORDER_FLOW_SNAPSHOT.md) | Panel ORDER FLOW SNAPSHOT: fuentes por fila, registry keys, flujo de datos, badge de freshness |
| [`docs/SIGNAL_HISTORY.md`](docs/SIGNAL_HISTORY.md) | Panel HISTÓRICO DE SEÑALES: flujo, signalsCatalog (~170 detectores), signalsStore, componente removido SignalHistoryTable |
| [`docs/ADR/`](docs/ADR/) | Architecture Decision Records. Clave: **ADR-0006** (throttle WallActor/StackingActor corta antes del tracker — desviación SCREENING), **ADR-0008** (sonda BLOQUEADA del clear-timing de `_current_position`), **ADR-0009** (native intrabar bracket exits — SHIPPED, default backtest; el que citar para brackets), **ADR-0010** (arquitectura de dos motores Legacy vs Nautilus canónico), **ADR-0011** (`refreshing_*` se queda en `None` — la fuente bucketed $100 no resuelve EXECUTION por precio; TradeTick rechazado; desbloqueo = L2 crudo Phase 5), passive-levels, footprint lifecycle, pipeline LLM v2 semantic |

### Regla de oro

- ¿Vas a **escribir un YAML y necesitás saber qué indicadores funcionan**? → `docs/BACKTEST_INDICATOR_TIERS.md`
- ¿Vas a tocar un **indicador**? → `manual/INDICATOR_MODULES_3X.md`
- ¿Vas a tocar el **motor de señales**? → `manual/ENTRY_DESIGN.md` + `docs/SIGNAL_ENGINE.md`
- ¿Vas a escribir/depurar un **YAML**? → `manual/MANUAL_YAML.md`
- ¿Vas a **backtestear / operar el motor Nautilus (canónico)**? → `docs/NAUTILUS_BACKTESTER_USAGE.md` (+ `docs/NAUTILUS_STATUS.md` para estado)
- ¿Vas a **hunt de edge a escala**? → Cribado Nautilus (`docs/NAUTILUS_BACKTESTER_USAGE.md`). El `docs/archive/INDICATOR_CACHE.md` (archivado) es del motor legacy
- ¿Vas a tocar el **frontend**? → `docs/FRONTEND_STYLE_GUIDE.md` + `docs/DOM_FOOTPRINT.md`
- ¿Vas a tocar **ORDER FLOW SNAPSHOT**? → `docs/ORDER_FLOW_SNAPSHOT.md`
- ¿Vas a tocar el **LLM Generator**? → `manual/GENERATOR.md` + `docs/LLM_GENERATOR.md`

---

## Engram — Memoria Persistente

Engram es la memoria persistente que sobrevive entre sesiones y compactaciones. Se activa automáticamente cuando hay información importante que guardar (decisiones de arquitectura, bugs no obvios, descubrimientos técnicos, preferencias del usuario). NO es un log de cada cambio — es memoria de lo que importa.
