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
AI Analysis Engine (en Lab; default `claude-sonnet-5`, mismo catálogo de OpenCode Zen que el LLM Generator) analiza en **horizonte swing** con indicadores acumulados, DOM 30s/SQLite y contexto macro. La estructura de fondo se lee en 1W/1M, pero el escenario que emite declara una validez de **3 a 10 días** — no es un análisis de meses ni de intradía. Los niveles del plan salen SOLO de fuentes estructurales (muros DOM **persistentes** con ventana de 168h, VP 1D/1W/1M, naked VPOCs, VWAP semanal/mensual, máximos/mínimos semanales) — nunca del snapshot instantáneo del DOM ni del 1H. Output exclusivo para lectura personal de Ramiro. Independiente de la operativa automatizada. Ver `docs/AI_MODULE.md` § "Horizonte swing".

---

## Reglas Críticas (no violar)

- **Si hay conflicto scalping vs swing → siempre priorizar scalping.**
- **Módulo AI nunca se conecta al Motor de Señales** ni condiciona la generación/evaluación de señales.
- **Los módulos de indicadores y el Motor de Señales son AGNÓSTICOS al origen de datos.** El mismo código funciona en live y backtesting. Solo cambia de dónde vienen los datos y a dónde van las órdenes.
- **FIDELITY backtest ↔ live/paper/real es INVIOLABLE.** Ver sección "Fidelity" más abajo. El propósito del backtester es validar estrategias que luego operarán en real. Si el backtester miente, todo lo demás es humo.
- **El backtester debe ser DETERMINÍSTICO.** Mismo código + mismos datos + misma config → bit-exact las mismas métricas. Si dos runs idénticos divergen, hay un bug. Tests en `backend/tests/test_backtest_determinism.py`.
- **Cribado (cache) NUNCA para PnL/WR.** El modo Cribado solo responde "¿genera señales?" (entry_times). Su PnL/WR es **aproximado** porque los exits se deciden al cierre de vela 5m (low/high/close), no tick por tick — gap by-design contra el Replay Nautilus. NUNCA rankear ni promover estrategias por el PnL/WR del Cribado, salvo las dos excepciones acotadas que siguen. **Excepción 1 (decisión del owner, 2026-11-12): prefiltro, nunca aprobación.** En el generador (AUTO/LLM) los filtros financieros que el operador configura pueden **descartar** candidatas sobre las métricas aproximadas del Cribado, solo para decidir cuáles se ganan un Replay Nautilus completo. Eso no las aprueba, no las ordena (el orden de la lista corta sigue siendo no financiero) y no las promueve: "aprobada" sale únicamente de un fresh Replay Nautilus. Ver `docs/LLM_GENERATOR.md` § "Gate de actividad y prefiltro financiero del Cribado". **Excepción 2 (decisión del owner, 2026-11-24), SOLO en la optimización pre-mint de `/campaigns`:** el PnL aproximado del Cribado puede **ordenar** qué puntos de la grilla se ganan un Replay Nautilus fresco (la base `p0000` siempre entra; los `shortlist_k - 1` lugares restantes van a los supervivientes con mayor PnL de Cribado, empates por orden de grilla). Ese orden solo selecciona qué se corre: no se guarda como evidencia de rendimiento, no aprueba ni rechaza nada, y el ganador lo decide únicamente el Replay fresco (`total_pnl_haircut / max_drawdown_abs`), seguido de toda la escalera (WFO, sensibilidad, escenarios, latencia, OOS). El LLM Generator NO está alcanzado por esta excepción. Ver `docs/CAMPAIGN_PIPELINE.md`.
- **Extensión del owner (2026-12-10), true WFO post-mint:** dentro del train de cada fold, el PnL de Cribado solo puede ordenar qué puntos reciben Replay fresco; los parámetros del fold los elige ese Replay, nunca Cribado. Cribado no aprueba ni decide verdicts.
- **Maker en Cribado: solo señales.** Evalúa como MARKET con TP normal y declara `execution_ignored: maker`, sin fills, PnL ni WR maker. Para estas candidatas no aplican las excepciones financieras de arriba: Generator usa solo actividad y Campaign elige los puntos para Replay por orden de grilla (`p0000` primero), tanto pre-mint como en true WFO.
- **Finalistas SIEMPRE con Replay Nautilus.** Cualquier estrategia que vaya a paper/real se valida con un fresh Replay Nautilus (`nautilus_trade_fill`, fills del `SimulatedExchange`), sin flags de cache.
- **La fidelidad se audita abriendo TRADES reales**, no solo gates/spot_check. Un gate que compara dos salidas del MISMO code path (snapshot-vs-snapshot) es ciego a los bugs de ese path. Comparar entry/exit prices trade-por-trade contra la verdad independiente.
- Las estrategias YAML (Paso 7) se diseñan primero para scalping (5m) e intradía (15m/1h). Swing es baja prioridad.
- **El edge se valida en dos pasos (motor Nautilus):** primero se FILTRAN candidatos con el modo **Cribado** (cache, rápido, solo "¿genera señales?") y luego se CONFIRMA el PnL de los finalistas con **Replay Nautilus** (fills del `SimulatedExchange`, fiel a paper/real). Ver "Terminología canónica de backtesting".
- DepthRecorder 30s/SQLite sirve al Módulo AI y monitoreo live. **Si está caído, el Módulo AI pierde su fuente PRIMARIA de niveles DOM** (muros persistentes) y degrada a Volume Profile/VWAP/price levels — lo declara en el prompt y en `confidence_metadata.persistent_depth`, nunca lo sustituye en silencio con el snapshot instantáneo. (DepthHFRecorder 1s/Parquet es del motor Legacy; DOM/WALLS/STACKING/EXHAUSTION y LAYERING/PULLING/SPOOFING/FLIPPING/LTHT/PASSIVE/PAY/REFRESHING están portados a Nautilus con trust tier SCREENING-only — no es un modo de ejecución: Cribado no tiene feed depth y los rechaza fail-closed; requieren fresh Replay Nautilus. El resto sigue siendo deuda técnica; ver `docs/BACKTEST_INDICATOR_TIERS.md`.)
- **STOP obligatorio antes de tocar la superficie hasheada del cache Cribado.** Cualquier edición a los archivos listados en "Superficie de invalidación del cache Cribado" (más abajo) cambia el `code_hash` e **invalida TODO el cache construido**: los días ya cacheados se vuelven simultáneamente STALE e invisibles para el skip-guard, y hay que reconstruirlos desde cero (horas de cómputo). Antes de editar cualquiera de esos archivos, **PARAR y pedir autorización explícita al owner**, informando qué se va a tocar y cuántos días de cache se van a perder. No es una recomendación: es un gate.
- **Nunca** agregar `Co-Authored-By` ni atribución AI en commits. Conventional commits únicamente.
- **Nunca** hacer build de la aplicación (frontend/backend app) después de cambios. Esta regla **no** prohíbe compilar los módulos nativos de Rust en `backend_nautilus/native/` (necesario para el motor de indicadores en Rust), ni correr tests o mediciones de backtest/cache en carpetas de trabajo aisladas.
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

### Programas: Data / Lab / Bots

Un repositorio, tres programas ([ADR-0015](docs/ADR/ADR-0015-rtb-flow-data-lab-split.md); operación: [runbook](docs/OPERATIONS_RUNBOOK.md)). Producción corre en modo split desde el corte del 2026-11-19; esto describe la topología, no garantiza salud actual ni habilita órdenes.

- **Data** (API 8000, UI TRADING 5174): captura Binance, recorders y profundidad 3.2; sirve los indicadores 3.0/3.1 calculados por el nodo, el snapshot AI y research de solo lectura. Ya no ejecuta el SignalEngine legacy.
- **Nodo de indicadores** (loopback 8002): actores Nautilus y motor Rust de 27 slots como Lab y bots, sin estrategia ni cliente de ejecución; supervisado por `scripts/indicator_node_supervisor.py`. Arranca desde checkpoint cálido `data/indicator_node_state`, tape local y catch-up REST; su caída no detiene la captura.
- **Lab** (API 8001, UI 5173 con `VITE_APP_PROFILE=lab`): Generator, generación/historial de IA, Probability, cache Cribado, backtest Nautilus, compare, robustez, campañas y LIVE/FLEET. Consume inputs privados de Data; reiniciar Lab no requiere reiniciar Data.
- **Bots**: procesos independientes supervisados por `scripts/trading_supervisor.py`; el cliente de mercado live actual conecta directamente a Binance. Los indicadores de decisión se calculan en los actores Nautilus del bot/backtest, nunca con indicadores de visualización de Data.

Arranque Windows: `scripts/start_data_split.cmd` (inicia automáticamente el nodo de indicadores si aún no está corriendo; `scripts/start_indicator_node.cmd` queda para reinicios o mantenimiento independiente del nodo), además de `scripts/start_lab.cmd`, `scripts/start_lab_ui.cmd` y `scripts/start_monitor.cmd`. El monitor comprueba el nodo por defecto.
Lab arranca con Rust (27 slots) por defecto; `set RTB_LAB_ENGINE=python` antes de `start_lab.cmd` vuelve a Python (rollback). Un `RTB_NATIVE_ENGINE` definido se respeta, salvo el rollback explícito.
Construir el caché de Cribado con la misma selección que Lab: Python y Rust tienen hashes distintos. Para rollback all-in-one ver el runbook; antes de cambiar código detener el supervisor Lab (Aplica solo al checkout operativo que ejecuta Lab, `C:/Users/Administrator/Desktop/RTB-Flow-v1.0`; los worktrees aislados en `.worktrees/` no requieren detener Lab.). El monitor no prueba caída completa del host.

El mismo set de indicadores y el mismo Motor de Señales corren en **live** (datos por WS) y en **backtest** (datos por replay de aggTrades parquet) — son AGNÓSTICOS al origen de datos. Lo que cambia es de dónde vienen los datos y a dónde van las órdenes.

```
BINANCE (WebSocket + REST)
    │
    ▼
DATA (captura, recorders, TRADING y API) ← Nodo de indicadores Nautilus/Rust :8002
    │    El nodo calcula 3.0 General y 3.1 Order Flow; Data no ejecuta los módulos legacy.
    │    LAB y BOTS usan sus propios actores Nautilus; backtest reproduce aggTrades parquet.
    │
    └──  MÓDULO 3.2 — Profundidad (DOM, Pulling, Stacking, Walls, Spoofing, Layering, Exhaustion)
              Motor Legacy: TODO (live + AI Engine), vía `BookTracker`.
              Motor Nautilus: DOM + WALLS + STACKING + EXHAUSTION (bucketed)
              + LAYERING/PULLING/SPOOFING/FLIPPING/LTHT/PASSIVE/PAY/REFRESHING (L2 crudo) portados (SCREENING-only,
              requieren fresh Replay Nautilus: Cribado no tiene feed depth y falla cerrado; su trust tier SCREENING-only sigue siendo non-promotable. The shipped EXPERIMENTAL sensitivity lane does not promote it either).
              Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement/Refreshing: sólo Replay; live rechaza con exit 2.
              lthttf_* sigue
              pendientes; no inventar aliases ni habilitar promoción — ver
              docs/BACKTEST_INDICATOR_TIERS.md y
              docs/NAUTILUS_L2_DEPTH_FEED_DESIGN_SPIKE.md.
              ├──→ DepthRecorder 30s/SQLite   (monitoreo live + AI Analysis Engine)
              └──→ DepthHFRecorder 1s/Parquet (acumulación; era el insumo del modo `full` legacy, hoy retirado)
    ▼
ACTORES NAUTILUS — 3.0 + 3.1 + 3.3; registry de indicadores
    ▼
MOTOR DE SEÑALES NAUTILUS — evaluación en bots y backtest (no en Data)
    │
    ├──→ MOTOR NAUTILUS (CANÓNICO) — backend_nautilus/, 27 actores 3.0+3.1+3.3
    │      canónicos + hasta 12 actores 3.2 SCREENING-only (DOM/WALLS/STACKING/
    │      EXHAUSTION/LAYERING/PULLING/SPOOFING/FLIPPING/LTHT/PASSIVE/PAY/REFRESHING) por claves explícitas
    │      ├─ Cribado (cache)      → filtrar candidatos compatibles (solo señales); sin feed depth, rechaza esas estrategias fail-closed
    │      ├─ Replay compat        → fills TradeSimulator (baseline/debug)
    │      └─ Replay Nautilus      → requerido para estrategias depth; fills SimulatedExchange (FIEL a paper/real) ← default
    │             └──→ Live paper / testnet / real (en progreso)
    │
    └──→ MOTOR LEGACY — backend/, componentes Data y rutas AI/Generator en Lab (screening SIEMPRE Cribado vía Nautilus; el opt-out legacy `use_nautilus=false` está RETIRADO ⇒ HTTP 400)
           Backtester legacy RETIRADO: POST /api/backtest/run|cancel ⇒ HTTP 410 ·
           scripts/run_backtest.py y llm_generator submit ⇒ exit 2 (sin engine en el repo)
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
├── backend/                       # componentes compartidos Data/Lab y motor Legacy en retiro
│   ├── main.py, lab_app.py, config.py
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
│   ├── backtest/                  # RETIRADO el motor: solo quedan data_loader, data_downloader, indicator_availability, retirement + coverage congelado
│   ├── ai_analysis/               # collector, dom_processor, prompt_builder, claude_client, ...
│   ├── generator/                 # GeneratorEngine, llm_designer, archetypes
│   ├── llm/                       # LLMProvider, AnthropicProvider, OpenCodeZenProvider, factory
│   ├── api/                       # routes, ws_server, generator_routes
│   ├── storage/                   # database.py (SQLite)
│   ├── utils/                     # logger, formatters, indicator_scheduler
│   └── tests/                     # pytest scope (ver sección Tests)
├── backend_nautilus/              # MOTOR NAUTILUS (CANÓNICO — todo desarrollo nuevo)
│   ├── indicators/                # ACTORES: general/ (3.0) + orderflow/ (3.1) + technical/ (3.3) + depth/ (3.2, hasta 12 actores SCREENING-only; ver NAUTILUS_RAW_DEPTH_REPLAY.md)
│   ├── registry/                  # adapter, bridge (Indicator Registry ↔ Nautilus)
│   ├── backtest/                  # BacktestEngine, cache (Cribado), simulator (TradeSimulator/compat)
│   ├── live/                      # TradingNode, FreshnessTracker, OI polling (paper/testnet/real)
│   ├── signals/                   # YAMLSignalStrategy (Nautilus)
│   ├── generator/, api/, utils/, tests/
├── frontend/src/                  # components, hooks, stores, pages, styles, utils, config, test
├── tests/                         # Tests del LLM Generator (FUERA del pytest.ini default — ver Tests)
├── scripts/                       # launchers Data/Lab/monitor, supervisor, lab_supervisor, trading_supervisor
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
> **Retiro del backtester legacy (LB-07):** la ejecución legacy ya no existe — `POST /api/backtest/run|cancel` responde HTTP 410 (payload `legacy_backtest_retired`), `scripts/run_backtest.py` y `llm_generator.py submit` salen con código 2, y los módulos del engine (`replay`/`simulator`/`metrics`/`report`/`config`/`indicator_cache` + `backtest_executor`) fueron **borrados** del repo. `scripts/run_backtest_nautilus.py` es el único camino de backtest. Detalle: `docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md`.
>
> **Guardrail crítico:** la migración NO se considera completa hasta que `YAMLSignalStrategy` envíe órdenes Nautilus y los fills/PnL salgan de `SimulatedExchange`/eventos Nautilus. El `TradeSimulator` actual es modo compatibilidad/paridad, no la ejecución final.
>
> Comandos Nautilus: `scripts/run_backtest_nautilus.py` / `scripts/run_live_nautilus.py` (con `.venv-nautilus`).
> Ver `docs/NAUTILUS_BACKTESTER_USAGE.md` para operación actual, `docs/NAUTILUS_STATUS.md` para estado/roadmap/gates, y `docs/archive/MIGRACION_NAUTILUS.md` solo como contexto histórico.
> Ver `docs/STRATEGY_PROMOTION_WORKFLOW.md` para el ladder de promoción backtest → screening → paper → testnet → real (gates y blockers en cada paso).

### L2 experimental — límite operativo

`nautilus_l2_fill` es un replay **EXPERIMENTAL, backtest-only, sensitivity-only y non-promotable** del Motor Nautilus; su input authority operator-owned exige `self_approved=false`. La secuencia autorizada es adquisición -> snapshot inmutable -> ReplayBundle v3 -> persistencia CLI/API atómica -> verificador `--repeat 2`. `captured_market` confirma inputs capturados, no queue/FIFO fidelity, paper/live parity, edge, PnL certification ni mainnet readiness. El **bucketed depth actor tier** y el carril L2 son independientes: queda pendiente la **calibrated book/queue/fill fidelity** y **neither grants promotion**. Raw L2 y aggTrade conservan identidad; fixture no certifica captura. Ante gap: CLEAR, supresión hasta reseed, motor fresco por segmento y censura de frontera; hash/validator/tamper/persistencia fallan cerrados, sin fallback. Esto preserva los **dos motores**: Motor Legacy y Motor Nautilus.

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

**Nuance "usa ticks":** cada aggTrade alimenta los indicadores; el Replay Nautilus también usa los ticks para matching de órdenes. Los **exits (SL/TP) por DEFAULT** ahora son **native intrabar bracket exits** (ADR-0009): SL/TP1/TP2 se submitean como órdenes nativas reduce-only al `SimulatedExchange`, que las llena **intrabar en el orden real de los ticks** (OCO/cancel, partial, condition exits y trailing nativo incluidos; determinístico). El escape hatch reversible es `--legacy-bar-exits`, que vuelve a la heurística legacy de cierre de vela 5m (`low→high→close`). Con maker y salidas por vela solo cuentan los precios desde el fill para la vela de entrada LIMIT; un TP post-only queda en el venue. **El default de brackets nativos aplica SOLO a BACKTEST.** El path **LIVE (paper/testnet/real) mantiene Default B** (salidas al cierre salvo TP post-only en maker paper/testnet) independientemente de `BacktestConfig.native_bracket_exits` — `YAMLSignalStrategy` pinea `_native_bracket_exits=False` cuando `config.live_mode=True` (salvo el opt-in `--native-brackets`, solo paper/testnet y rechazado en mainnet; ver ADR-0009 "Live opt-in"), hasta que el owner valide explícitamente los native brackets contra fills reales de paper (Default B). Ver `docs/ADR/ADR-0009-native-intrabar-bracket-exits.md` (no confundir con ADR-0008, que es la sonda separada, aún BLOQUEADA, del clear-timing de `_current_position`), `openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/` y `docs/NAUTILUS_BACKTESTER_USAGE.md`.
>
> La validación testnet con `--native-brackets` ya empezó: hubo un trade real; la comparación trade por trade contra Replay sigue pendiente. El opt-in es solo para paper/testnet, está OFF por defecto y mainnet lo rechaza.
>
> **Honestidad (Default B, no sobre-vender):** como los modelos de salida por defecto de Replay (native brackets) y live (bar-close legacy) son **distintos**, el **Replay Nautilus NO es bit-idéntico al live** para la misma señal — y no lo será hasta que los native brackets se validen en paper (Default B). Gap por-trade medido (auditoría sobre el fixture committeado de 50k aggTrades): en condiciones normales es **chico** (centavos a pocos USDT, decenas de segundos), pero en **eventos rápidos de SL** (el precio barre el stop intra-vela) puede ser **mayor** — el native llena intrabar en el tick real que cruzó el nivel, el legacy bookea al `low→high→close` de la vela 5m. Es divergencia **by-design y ya aceptada** (es la razón misma del gate). No tratar un PnL de Replay Nautilus como predicción bit-a-bit del live hasta Default B. (Los breakdowns de WR por-razón ahora sí son label-consistentes entre carriles para un stop movido por trailing — ambos bookean `trailing_stop`: FIX G etiqueta el carril bar-close/live en `ExitManager.check_exit` step 1 (`exit_manager.py`) Y el carril native on-fill del backtest default en `on_order_filled` (`yaml_signal_strategy.py`, vía `_bracket_sl_trailing_raised`) — pero paridad de label ≠ paridad de fill, ni de precio ni de PnL.)

**`simulator.py` (no confundir):** el simulador del motor Legacy (`backend/backtest/simulator.py`) fue **borrado** con el retiro del backtester legacy — el único `simulator.py` que queda es `backend_nautilus/backtest/simulator.py` = `TradeSimulator`, un **modelo de fills DENTRO de Nautilus** (portea lógica legacy, rol compat/baseline).

---

## Estado del Proyecto

> **Leyenda de estado (pasos operativos 8-10).** Se distingue el **CARRIL** (infraestructura construida y funcional) del **MILESTONE** (una estrategia validada realmente operando). Un carril puede estar ✅/🟡 mientras su milestone sigue ⏳/⛔ — no es contradicción. `✅` hecho · `🟡` carril listo, milestone pendiente · `⏳` no empezado / pendiente · `⛔` bloqueado.

| Paso | Descripción | Estado |
|------|-------------|--------|
| Paso 1 | Conexión Binance + Motor de Datos | ✅ |
| Paso 2 | Frontend React básico | ✅ |
| Módulo 3.0/3.1/3.2 | General/OrderFlow desde el nodo Nautilus; Depth en Data | ✅ |
| Paso 4 | Motor de Señales Nautilus (convergencia directa); runtime legacy retirado de Data | ✅ |
| Paso 5 | Motor de Backtesting Legacy (fast/precise/full) — **RETIRADO** (HTTP 410 / CLI exit 2; engine borrado). Todo backtest va por Nautilus. Ver `docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md` | ✅ |
| Módulo AI | AI Analysis Engine en Lab; snapshot de lectura en Data | ✅ |
| DepthRecorders | 30s/SQLite + 1s/Parquet | ✅ |
| Supervisores | Data, nodo de indicadores y Lab independientes; `trading_supervisor.py` supervisa bots por proceso | ✅ |
| LLM Generator | Lab: Zen `deepseek-v4.1-flash` default, OpenAI directo o Anthropic directo (Claude 5.5); fallback por créditos Zen → OpenAI `gpt-6.1-sol`. Carril milestone (default de la UI, con prompt v2 y DeepSeek) y classic experimental. Plan V3 opt-in por run solo en classic; `max_tokens` default 8192. Rechazos antes de Cribado no se pueden guardar. Experimentos A/B 2026-11-23/24 (prompt, carril, 9 modelos; ningún default cambió): [`docs/generator_evals/AB_RESULTS_SUMMARY.md`](docs/generator_evals/AB_RESULTS_SUMMARY.md). `VALIDATED` en milestone = pasó el Replay fresco acotado, no rentable | ✅ |
| **Nautilus backtester** | **backend_nautilus/ — BacktestEngine + actores 3.0/3.1/3.3; `nautilus_trade_fill` default; Cribado cache + Generator default (`use_nautilus=True`, `ed2ed5b`); gates CI. Ver `docs/NAUTILUS_STATUS.md`.** | **✅ (B3 PR4 paralelo terminado; carril P1.3 shippeado como EXPERIMENTAL de sensibilidad (shipped EXPERIMENTAL sensitivity lane), independent from the SCREENING-only, non-promotable `RawL2Snapshot` + `LayeringActor` tier; calibrated book/queue/fill fidelity pendiente. Opt-out legacy retirado: `use_nautilus=false` ⇒ HTTP 400)** |
| **Nautilus live** | **TradingNode + FreshnessTracker + OI REST polling; paper `nautilus_trade_fill` nativo (Phase 4 ✅); testnet automation B4 ✅; carril mainnet construido y gateado OFF (Paso 8). Ver `docs/NAUTILUS_STATUS.md` §4.3.** | **✅ paper + testnet · ✅ mainnet lane built (gated) · ⛔ B5 validación empírica capital real** |
| Paso 6 | Sensibilidad y Robustez — Familia A (bootstrap/MC/DSR/PBO/what-if) + Familia B (WFO purged folds + Optuna) + Fase C (stress scenarios) MERGEADAS a master; frontend `/robustness` (RobustnessPanel + `WfoFoldsTable` + `SensitivityHeatmap` + `ScenarioStressTable`) mergeado; **gate 6C `promotion_gate` cableado en DOS carriles con políticas DISTINTAS (Finding F, judgment day round de fix — no confundir una con la otra): el carril launcher (`_check_robustness_receipt`, `scripts/run_live_nautilus.py`, paper/testnet-exec) es hard-gate fail-closed; el carril del LLM Generator (`backend/api/generator_routes.py:~1725-1734`, `check_robustness_receipt` sobre `POST /strategies/{id}/save`) es strict-on-evidence/defer-on-absence — SOLO bloquea un receipt FRESCO y conocido-malo (`422`), pero deja pasar con `"robustness": "unvalidated"` ante ausencia/staleness/hash-mismatch (mismo degrade en el `ImportError` de `generator_routes.py:1677-1682`); la respuesta añade `robustness_reason="no_receipt"` si no existe evidencia, `"stale_or_unbound"` si existe pero está stale/no liga al YAML, o `"gate_unavailable"` ante `ImportError`. El `ImportError` se loguea ERROR; ausencia/staleness/no-binding, WARNING. NO es un espejo fail-closed completo del launcher**. Ver `docs/PASO6_ROBUSTNESS_PLAN.md` y `docs/STRATEGY_PROMOTION_WORKFLOW.md:295-322` (fuente de verdad de la política del Generator). | **✅ (pendiente menor: visual QA manual de `/robustness`)** |
| Paso 7 | Crear y probar estrategias | ⏳ (19/31 estrategias compatibles con Cribado; 12 requieren fresh Replay Nautilus por depender de depth. Primer Cribado de 39 días, 2026-07-25→2026-09-01: 0 candidatos operativos de 14. Las seis que emitieron señales son fixtures/no edge declarados; las ocho estrategias intencionales sin señales tuvieron condiciones sobre-restrictivas, no datos ausentes.) |
| Paso 8 | Motor de Ejecución (trading real) — carril `--real`/`--mainnet-exec` construido y **gateado OFF por defecto** (cadena de 5 gates fail-closed: 3 dentro de `assert_mainnet_safe` + 2 en el call site — confirm-token, dry_run; HTTP nunca arma mainnet). Reconciliación al reiniciar es **fail-closed**: cualquier posición persistida/ambigua al reiniciar mainnet ⇒ el carril **rehúsa armarse** (resume real mid-trade es follow-up de Paso 5). Requiere evidencia sostenida de testnet + arming manual del operador antes de operar con capital real. | **✅ construido, gateado** |
| Paso 9 | Paper Trading | 🟡 **carril** nativo construido (Phase 4 ✅, `nautilus_trade_fill`) · **milestone** ⏳ (sin estrategia validada que promover — depende de Paso 7) |
| Paso 10 | Producción capital real | 🟡 **carril** mainnet construido y hard-gated OFF (5 gates fail-closed, Paso 8) · **milestone** ⛔ BLOCKED por B5 (validación empírica testnet + arming manual) |
| Paso 11 | Dashboard avanzado + multi-bot | 🟡 (carril multi-nodo **backend** construido — `scripts/trading_supervisor.py` ~1073 líneas + tests, corre N nodos aislados por proceso con crash-isolation; **MVP frontend de Fleet shippeado** en `/fleet` con `FleetPage` + `useFleetState` + tests; quedan diferidas las fases 2+ de `docs/MULTIBOT_FLEET_DASHBOARD_DESIGN.md`: PnL agregado, alertas, edición de config y daemonización) |

Antes del motor Rust (2026-12-02) VP, BarStats, Footprint y Sweep ya tenían ports nativos; desde #318–#323 los 27 actores canónicos corren en Rust (opt-in por `RTB_NATIVE_ENGINE`, Lab con los 27 slots por defecto desde #324). Ver [cierre de performance](docs/research/RUST_VP_AND_CACHE_SPEED_2026_12.md).

**Caché Cribado vigente (2026-12-08):** Rust con los 27 slots, `code_hash=c8a6bfa8ef1f62c8`, cubre 2026-01-01→2026-10-26 (299 días). El rebuild usó 5 workers, chunks de 60 días y warmup de 60 días: 39.273 s (10,9 h), ~12 GB; las correcciones de los chunks 1 y 2 tardaron 44.881 s (12,5 h) y 43.140 s (12,0 h) en paralelo. Cobertura por contenido: 0 días descubiertos, todos con 60 días de warmup; Lab ve cobertura completa. Paridad Python/Rust: 576/576 snapshots; Cribado vs Replay: 53/53 y 14/14 entradas. Ver [detalle](docs/NAUTILUS_BACKTESTER_USAGE.md). No fijar el hash ni la cobertura como estado actual: descubrirlos desde el checkout y el contenido del caché:

```bash
python -B -c "from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus; print(_compute_hash_for_backend_nautilus())"
python -B -c "from backend_nautilus.backtest.cache import check_nautilus_cache_coverage; r=check_nautilus_cache_coverage('2026-01-01','2026-06-30'); print('code_hash:', r.resolved_context.code_hash); print('uncovered_dates:', r.uncovered_dates); print('build_command:', r.build_command)"
```

`GET /api/cache/nautilus-status` is a fast filename-only estimate. Consumers MUST inspect `coverage_method`; `filename_estimate` is not equivalent to the content-loading truth from `check_nautilus_cache_coverage()`. Historical machine-specific timings and build settings are evidence about that run, not universal operating defaults. See `docs/NAUTILUS_BACKTESTER_USAGE.md` for the current commands.

> **OI histórico — límite de Binance:** el historial local grabado actualmente comienza el 2026-07-25. El endpoint `/futures/data/openInterestHist` solo sirve los **últimos ~30 días**. El OI antes de feb-13 es **irrecuperable** (pasó la ventana). Solo se acumula hacia adelante (recording diario). Consecuencia: en caches que cubran enero/principio de febrero, los indicadores de OI (oi_squeeze, OI percentil, market mode TRANSITION por OI) quedan **under-seeded** — backtestear estrategias dependientes de OI en ventanas **feb-13 en adelante**. El build NO falla: en los periodos sin dato el OI **degrada a `None`/skip** (ya no fabrica un `0.0` imposible — un OI real nunca es cero) y emite un warning rate-limited; la paridad bit-exact del rango CON data queda intacta.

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
# Opcional: provider `openai` directo del LLM Generator (Responses API).
OPENAI_API_KEY=...
OPENCODE_ZEN_API_KEY=...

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
# See docs/REAL_OPERATION_GUIDE.md (operator guide, Spanish),
# docs/STRATEGY_PROMOTION_WORKFLOW.md Step 5 and docs/NAUTILUS_STATUS.md §4.3.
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
# Only finished real testnet sessions whose snapshot proves mode=testnet,
# gate_status enabled/dry_run=false, execution_venue=binance_testnet and
# venue_order_ids on a CLOSED trade count; plain --testnet simulated fills and
# old snapshots never count. Sessions in logs/mainnet_evidence.json only COUNT
# toward MAINNET_MIN_TESTNET_SESSIONS if their ended_at is within this many
# days. Generate the file with scripts/derive_mainnet_evidence.py (never hand-curate).
MAINNET_EVIDENCE_MAX_AGE_DAYS=30

# ── Live API auth (opt-in, default OFF) ──
# When set, the MUTATING live endpoints (/start /stop /flatten) require the caller
# to send this token (header X-RTB-Live-Token or Authorization: Bearer). Unset =
# no auth (backward-compat) — in that case the live API MUST stay bound to loopback.
# Paper/testnet with BACKEND_HOST outside loopback requires a non-empty token;
# startup emits an advisory WARNING if it is absent (it does not block startup).
RTB_LIVE_API_TOKEN=
```

> **Split — variables de proceso:** los launchers configuran `RTB_DB_PATH` absoluto compartido, `RTB_DATA_RESEARCH_INPUTS=1`, `RTB_DATA_AI_INPUTS=1`, `RTB_LAB_GENERATOR=1`, `RTB_LAB_AI=1`, `RTB_LAB_AI_DATA_PORT=8000` y `RTB_LAB_RESEARCH_DATA_PORT=8000`. Data usa `--split` / `RTB_LAB_EXTERNAL`; Lab abre la base existente, no migra el schema de Data. Credenciales Telegram en `%LOCALAPPDATA%\RTB-Flow\telegram_monitor.ini`, fuera del repo y nunca en `.env`; sin valores reales en documentación. Ver [ADR-0015](docs/ADR/ADR-0015-rtb-flow-data-lab-split.md).

> **DepthL2RawRecorder tuning — OJO: env de PROCESO, NO `.env`.** El recorder de L2
> crudo (diffs `@depth@100ms` + checkpoints del book) alimenta el backfill del
> Liquidity Heatmap y, as a future calibrated fidelity follow-up, book/queue/fill work for P1.3 (`nautilus_l2_fill`).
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
> deja por debajo del de régimen. El nodo de indicadores arranca por separado con estado
> cálido; reiniciar Data sigue interrumpiendo la captura. Ver `docs/DEPTH_AND_SUPERVISOR.md`.

> **Nota honesta (Paso 8 / S4):** el kill-switch de daily-loss usa el ledger persistente
> por lane/cuenta del día UTC (resultados realizados con comisiones + pérdida abierta),
> NO el saldo/equity REAL del venue; reinicios o `session_id` nuevos no resetean el
> presupuesto y las operaciones manuales en la misma cuenta no se cuentan. El
> `account_status` del cockpit SÍ muestra el balance real del venue (`source: "venue"`)
> como telemetría. Ver `docs/REAL_OPERATION_GUIDE.md`.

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
# Tests del backend Legacy (scope default de pytest.ini)
pytest

# Tests del motor Nautilus CANÓNICO (requiere su venv)
.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests

# Suite Nautilus completa local (guard contra build de cache activo)
.venv-nautilus/Scripts/python.exe scripts/run_full_nautilus_suite.py

# Tests del LLM Generator (carpeta tests/ raíz, FUERA del scope default)
pytest tests

# Tests del frontend (Vitest + Testing Library)
cd frontend && npm test          # run-once
cd frontend && npm run test:watch # watch mode (re-corre al cambiar)
```

**OJO:** `pytest.ini` tiene `testpaths = backend/tests`: un `pytest` solo ejecuta el suite del backend Legacy. No ejecuta `backend_nautilus/tests` ni la carpeta `tests/` raíz del LLM Generator. El motor Nautilus es CANÓNICO y su suite debe correrse explícitamente con `.venv-nautilus/Scripts/python.exe`; usar el Python del sistema provoca errores de colección por dependencias ausentes. Si modificás Nautilus o el LLM Generator, corré además su comando específico.

**Suite completa Nautilus local:** `scripts/run_full_nautilus_suite.py` resuelve el repo desde `__file__`, ejecuta exactamente `.venv-nautilus/Scripts/python.exe -u -m pytest backend_nautilus/tests` y deja el estado de una línea en `logs/full_suite_status.txt`; su salida completa queda en `logs/full_suite_YYYYMMDD_HHMMSS.log`. Se implementó en Python porque la detección de procesos, captura directa del exit code, parsing del resumen y rotación de logs son preocupaciones cruzadas testeables sin depender de shell. Antes de lanzar pytest, el runner bloquea de forma fail-closed si detecta `python.exe`/`pythonw.exe` ejecutando `build_cache_nautilus.py`; si la inspección es incierta, registra `SKIPPED` y no lanza la suite. Los tests del runner escriben con `tmp_path`, pero algunos tests Nautilus leen datos/cache del repo: no existe aislamiento universal.

**Programación local (Windows):** la cobertura amplia vive en una tarea diaria local a las 03:00; el runner no registra la tarea:

```bat
schtasks /Create /TN "RTB-Flow-Nautilus-Full-Suite" /TR "\"C:\Users\Administrator\Desktop\RTB-Flow-v1.0\.venv-nautilus\Scripts\pythonw.exe\" \"C:\Users\Administrator\Desktop\RTB-Flow-v1.0\scripts\run_full_nautilus_suite.py\"" /SC DAILY /ST 03:00 /RL LIMITED /F
schtasks /Delete /TN "RTB-Flow-Nautilus-Full-Suite" /F
```

Se usa `pythonw.exe` para que la tarea no abra consola. Los fidelity gates verdes no son evidencia de la suite completa: el scope PR referencia 22 de 487 archivos y deja 465 fuera; nightly referencia 23 de 487 porque agrega `test_native_parity_multiday.py` y deja 464 fuera. La guardia anti-build evita acceso concurrente al cache-build; no convierte en aislados los tests que leen datos/cache del repo.

**Tests del frontend:** archivos `*.test.jsx`/`*.test.js`/`*.test.ts`/`*.test.tsx` junto a sus componentes en `frontend/src/`. Setup global en `frontend/src/test/setup.js`. El conteo del 2026-12-08 es de **150 archivos de test y 1.394 tests Vitest aprobados** bajo `frontend/src/`, cubriendo components, hooks, stores, utils, config y pages; agregar nuevos siguiendo el mismo patrón cuando se toque UI compleja.

---

## Patrones para Tareas Comunes

### Agregar un indicador nuevo
> **Dos motores:** los pasos de abajo son del motor **Legacy** (`backend/indicators/`). Para que un indicador esté disponible en el **backtest/live Nautilus** (canónico) hay que portarlo como **actor** en `backend_nautilus/indicators/{general|orderflow|technical|depth}/` y registrarlo en `backend_nautilus/registry/`. Nautilus tiene `depth/` para DOM/WALLS/STACKING/EXHAUSTION y los actores raw-L2 Layering/Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement/Refreshing: SCREENING-only, fresh Replay Nautilus; Cribado falla cerrado sin feed depth. Los siete nuevos quedan bloqueados en live (exit 2), incluso con `--allow-screening-depth-live`, que sigue siendo exclusivo de Layering y no concede promoción. Sólo se aceptan claves publicadas explícitas; `lthttf_*` sigue sin soporte. Ver `docs/NAUTILUS_RAW_DEPTH_REPLAY.md` y la deuda restante en `docs/BACKTEST_INDICATOR_TIERS.md`.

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
5. Probar con Nautilus: para estrategias compatibles, Cribado verifica solo si genera señales; si referencia depth, usar directamente fresh Replay Nautilus porque Cribado falla cerrado sin feed depth. Todo finalista requiere fresh Replay Nautilus (`scripts/run_backtest_nautilus.py`) para PnL.

### Debuggear el supervisor
- `python scripts/supervisor.py status` — estado supervisor + backend + frontend + recorder
- `python scripts/supervisor.py log --lines 100` — últimas 100 líneas
- `logs/supervisor.log`, `logs/backend.log`, `logs/frontend.log`
- Si el backend crashea con HFRecorder activo, se pierde el buffer en memoria (máx 1h de datos).

### IndicatorScheduler — desacoplamiento de cómputo
Data publica snapshots en el ciclo de `INDICATOR_SCHEDULER_INTERVAL_S` (2s default): 3.0/3.1 llegan del nodo y 3.2 permanece en Data. El scheduler no evalúa el SignalEngine legacy. Métricas: `GET /api/scheduler/stats`.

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
# Windows: split Data/Lab (start_data_split.cmd inicia el nodo si no está corriendo; UI Lab y monitor en primer plano)
scripts/start_data_split.cmd
scripts/start_lab.cmd
scripts/start_lab_ui.cmd
scripts/start_monitor.cmd
# Reinicio o mantenimiento independiente del nodo de indicadores:
scripts/start_indicator_node.cmd
python scripts/supervisor.py status
python scripts/supervisor.py log --lines 100
.venv-nautilus/Scripts/python.exe scripts/lab_supervisor.py status
.venv-nautilus/Scripts/python.exe scripts/lab_supervisor.py log --lines 100
# Lab stop antes de cambiar código; Data se reinicia solo con plan de captura.
.venv-nautilus/Scripts/python.exe scripts/lab_supervisor.py stop
# Rollback all-in-one: consultar docs/OPERATIONS_RUNBOOK.md antes de detener Data.
# supervisor.py start [--split] guarda el modo; un backend activo no cambia de modo.
# Bots: python scripts/trading_supervisor.py --node strategy=<nombre> (o --config <archivo>)

# Backend manual
python -m uvicorn backend.main:app --app-dir <ROOT_DIR_ABSOLUTE> --host 0.0.0.0 --port 8000 --no-proxy-headers --reload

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
C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy momentum_long --from 2026-03-01 --to 2026-03-31 \
    --capital 1000 --leverage 5 --verbose
# Cribado (cache, rápido, SOLO señales — NUNCA confiar PnL/WR):
C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py --strategy momentum_long \
    --from 2026-03-01 --to 2026-03-31 --use-nautilus-cache
# Construir el cache de Cribado:
python scripts/build_cache_nautilus.py --from 2026-01-01 --to 2026-06-30
# --execution-mode: nautilus_trade_fill (default/canónico) | compat_fixed_slippage (baseline) | nautilus_l2_fill
# Referencia completa + ladder de modos: docs/NAUTILUS_BACKTESTER_USAGE.md

# ───── BACKTEST LEGACY — RETIRADO (no existe ejecución que invocar) ─────
# POST /api/backtest/run y /api/backtest/cancel ⇒ HTTP 410 (payload `legacy_backtest_retired`).
# scripts/run_backtest.py y llm_generator.py submit ⇒ exit 2 (mismo JSON en stderr),
#   antes de cualquier import del engine, DB o log. `--help` y `--info` siguen.
# `--build-cache`/`--build-cache-dir` ya NO existen. Historial y disponibilidad siguen:
#   GET /api/backtest/runs, GET /api/backtest/data-availability, GET /api/backtest/status (idle).
# Reemplazo canónico: scripts/run_backtest_nautilus.py (bloque de arriba).

# Indicator Stream Cache LEGACY (motor viejo; el cache Nautilus es build_cache_nautilus.py de arriba)
# RETIRADO Y FÍSICAMENTE BORRADO (LB-07): `build_cache_incremental.py`, `POST /api/cache/build`,
#   `DailyCacheBuilder`/`CacheBuilder`/`CacheReader`/`replay_strategy_from_cache` ya NO existen.
#   No hay forma de producir más cache legacy; lo que quede en disco no tiene lector vivo
#   (GET /api/cache/status lo cuenta por nombre de archivo, `coverage_method=filename_estimate`).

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

> **Modos legacy `fast`/`precise`/`full`** (motor `backend/`, `run_backtest.py`) están **RETIRADOS**: no queda ejecución legacy que invocar (HTTP 410 en run/cancel, exit 2 en CLI) y los módulos del engine fueron borrados del repo. Todo backtest va por el motor Nautilus de arriba.

- **Ejecución maker:** Replay Nautilus fresco con brackets nativos o salidas por vela; comparar `cross` vs `touch` en Lab. Campaign usa `cross` y conserva ambos carriles donde los exige; Generator lo ofrece por corrida. Paper/testnet admiten entrada LIMIT y TP post-only; mainnet admite entrada LIMIT GTX detrás de los cinco gates, sin TP post-only ni brackets nativos. Paper es diagnóstico; no hay validación empírica maker en testnet/mainnet. Ver [ADR-0016](docs/ADR/ADR-0016-maker-limit-execution.md).

**Logs en backtest:** `signal=HOLD` → DEBUG (silencioso). `signal=LONG/SHORT` → INFO. Live mode → INFO siempre.

---

## Superficie de invalidación del cache Cribado (code_hash) — GATE DE AUTORIZACIÓN

> ⛔ **Editar cualquier archivo de esta lista invalida TODO el cache Cribado ya construido.**
> El skip-guard de `build_cache_nautilus.py` busca por clave canónica que **incluye el
> `code_hash`**: si el hash cambia, los días ya cacheados quedan **STALE e invisibles a la
> vez** — no se reusan y hay que reconstruirlos. Un rebuild son **horas** de cómputo
> (referencia medida: 299 días, 5 workers, ~10,9 h y ~12 GB).
>
> **Regla operativa (no negociable):** antes de editar cualquiera de estos archivos, **PARAR
> y pedir autorización explícita al owner**, diciendo qué archivo se toca y cuántos días de
> cache se pierden. Vale para agentes y para humanos. Si hay un build EN CURSO, la respuesta
> por default es NO: esperar a que termine.

Fuente de verdad: `_HASHED_INDICATOR_DIRS` / `_HASHED_SPECIFIC_FILES` y
`_compute_hash_for_backend_nautilus()` en `backend_nautilus/backtest/cache.py`.
**Si esa lista cambia, actualizar esta sección.**

### ⛔ Invalida el cache

Con `RTB_NATIVE_ENGINE` vacío (Python por default), se hashean los directorios y
archivos listados abajo, además de los campos relevantes de config, la versión
esquema y la versión de NautilusTrader. El rebuild posterior a la migración quedó
registrado en «Caché Cribado vigente (2026-12-08)».

**Directorios completos** (walkeados con `rglob('*.py')`):

```
backend_nautilus/indicators/general/
backend_nautilus/indicators/orderflow/
backend_nautilus/indicators/technical/
```

**Archivos individuales** (`_HASHED_SPECIFIC_FILES`, 12):

```
backend_nautilus/backtest/bar_snapshot_actor.py
backend_nautilus/backtest/engine_runner.py
backend_nautilus/backtest/actor_planner.py
backend_nautilus/backtest/cache_build_core.py
backend_nautilus/backtest/data_loader.py
backend_nautilus/registry/adapter.py
backend_nautilus/data/catalog_helpers.py
backend_nautilus/data/klines.py
backend_nautilus/data/klines_1d.py
backend_nautilus/data/oi_lookup.py
backend_nautilus/indicators/base_accumulator_actor.py
backend_nautilus/indicators/errors.py
```

**Selección nativa:** si `RTB_NATIVE_ENGINE` selecciona slots, la identidad
agrega la selección ordenada y, además de la superficie Python anterior:

- `backend_nautilus/indicators/native_engine_actor.py`;
- `backend_nautilus/native/engine_native.py` y `backend_nautilus/native/footprint_native.py`;
- `backend_nautilus/native/artifacts/<primeros-16-del-SHA256>/rtb_indicator_engine.pyd`,
  cuyo SHA256 se verifica contra el pin;
- el SHA256 de `backend_nautilus/native/engine/Cargo.toml`, `Cargo.lock` y
  todos los archivos bajo `engine/src/**`, con rutas relativas y contenidos
  normalizados a LF. El digest debe coincidir con `SOURCE_SHA256` o falla cerrado.

La selección nativa tiene identidad separada; no implica que la paridad ya esté
probada. Los archivos Python y el `.pyd` de esa lista se leen obligatoriamente
cuando hay selección nativa.

**Más dos palancas menos obvias:**

- `CACHE_SCHEMA_VERSION` en `backend_nautilus/backtest/cache.py` — palanca humana para
  cambios de forma de schema DENTRO de `cache.py` que ningún archivo hasheado cubre.
- ⚠️ **`backend_nautilus/backtest/config.py` — TRAMPA.** El hash de config es
  **blacklist-based y fail-CLOSED**: se hashea **todo** campo anotado de `BacktestConfig`
  **excepto** los de `_CACHE_EXECUTION_ONLY_CONFIG_FIELDS` (`execution_mode`,
  `native_bracket_exits`, `maker_fee`/`taker_fee`, `slippage_pct`, `leverage`,
  `sizing_mode_override`, `initial_capital`, `date_from`/`date_to`, …).
  ⇒ **Agregar un campo NUEVO a `BacktestConfig` invalida el cache por default.** Es
  fail-closed a propósito (prefiere un rebuild inútil antes que un cache silenciosamente
  podrido), pero hay que saberlo antes de tocarlo.

### ✅ NO invalida el cache — seguro durante un build

```
backend/                                     ← motor Legacy ENTERO
frontend/
docs/  ·  CLAUDE.md  ·  openspec/  ·  .github/
backend_nautilus/api/  ·  campaign/  ·  analysis/
backend_nautilus/indicators/depth/           ← NO está en _HASHED_INDICATOR_DIRS
backend_nautilus/backtest/simulator.py       ← excluido a propósito
backend_nautilus/backtest/metrics.py         ← excluido a propósito
backend_nautilus/backtest/nautilus_cache.py  ← exclusión ADR-4 (test negativo
                                                test_code_hash_coverage.py:112-133)
```

`simulator.py` y `metrics.py` están excluidos porque actúan sobre **fills/PnL
post-evaluación**, no sobre el stream de registry que el cache snapshotea.

`indicators/depth/` no está hasheado porque `DepthSnapshotActor` es **additive/gated** y no
forma parte de `FULL_ACTOR_ORDER`. **Pero ojo:** registrar un actor depth NUEVO toca
`actor_planner.py`, que **sí** está hasheado.

### Verificar el hash y la cobertura antes/después

```bash
# Python default (vacío), y selección nativa de los 27 slots; usar el Python del entorno instalado.
RTB_NATIVE_ENGINE='' .venv-nautilus/Scripts/python.exe -B -c "from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus; print(_compute_hash_for_backend_nautilus())"
RTB_NATIVE_ENGINE='absorption,aggressive,bar_stats,changepoint,cvd,delta,extras,flow_confluence,flow_ema,footprint,funding,general_accumulators,imbalance,level_rejection,liquidation,net_positions,ohlcv,oi_signals,oi_tracker,price_levels,sweep,technical,trapped,velocity,volume_profile,vwap,vwap_multiperiod' .venv-nautilus/Scripts/python.exe -B -c "from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus; print(_compute_hash_for_backend_nautilus())"

RTB_NATIVE_ENGINE='' .venv-nautilus/Scripts/python.exe -B -c "from backend_nautilus.backtest.cache import check_nautilus_cache_coverage; r=check_nautilus_cache_coverage('2026-01-01','2026-10-26'); print(r.resolved_context.code_hash); print('uncovered:', len(r.uncovered_dates))"
```

Para consultar cobertura nativa, ejecutar el comando de cobertura con la misma
selección `RTB_NATIVE_ENGINE` del build. Estos ejemplos usan sintaxis de shell;
en Windows `cmd` configurar la variable con `set` antes de invocar Python.

Si el `code_hash` cambió y no lo esperabas, alguien tocó la superficie de arriba.

**Identidad y fin de línea (EOL):** el `code_hash` incluye la versión instalada de
NautilusTrader: un upgrade invalida los caches anteriores y exige rebuild. El hash elimina
`\r` de cada input, por lo que LF y CRLF producen la misma identidad. El alias histórico
`671fa38ee0a9f268` solo correspondía al hash anterior `ed244264f188eb38`; los hashes
ligados a versión no reutilizan esa identidad. Los demás campos y validaciones siguen
vigentes; no modificar la superficie hasheada sin autorización.

### Warmup: el chunk 0 arranca FRÍO por diseño

`chunk_with_warmup()` (`cache_build_core.py`) **no** inyecta warmup al chunk 0 —
`--warmup-before-from` default `0`. Con `--warmup-days 60` (default, ADR-0012), en una
ventana corta eso deja los indicadores de alto TF en `None` durante todo el primer chunk.
Para una ventana de pocas decenas de días, construir con:

```bash
--chunk-days 60 --warmup-before-from 60
```

Requiere aggTrades disponibles para los 60 días previos a `--from`. El cold start **no es
silencioso**: ADR-0012 eligió gate de convergencia a nivel actor, así que los actores emiten
`None` hasta converger (honesto), no un valor sesgado. Ver
`docs/ADR/ADR-0012-highTF-cache-convergence-mask.md` para las 10 keys que quedan
enmascaradas **sin importar el warmup**.

---

## Indicator Stream Cache — LEGACY (motor `backend/`) — SUBSISTEMA BORRADO

> 🪦 **Leé esto antes que nada: este cache ya no existe como código.** Con el retiro
> del backtester legacy (LB-07) el subsistema fue **físicamente eliminado**:
> `backend/backtest/indicator_cache.py` (con `DailyCacheBuilder`/`CacheBuilder`/
> `CacheReader`), `replay_strategy_from_cache` y su último productor
> (`scripts/run_backtest.py --build-cache-dir`) **no existen más**. No hay forma de
> producir ni de evaluar contra este cache desde el código; solo queda la referencia
> histórica en `docs/archive/INDICATOR_CACHE.md`.
>
> - **Sin productor ni lector.** El resolver que lo consumía
>   (`GeneratorEngine._resolve_cache_dir` / `_cache_covers_range`) había sido
>   retirado como dead code; el builder dedicado (`build_cache_incremental.py` /
>   `POST /api/cache/build`) fue borrado en el retiro 3.8b; y el último productor
>   (`--build-cache-dir` como side-effect de un backtest legacy) desapareció junto
>   con el motor. `scripts/profile_cache_replay.py` quedó como stub de rechazo
>   (imprime el contrato de retiro y sale con código 2).
> - **`GET /api/cache/status` sigue**, pero solo como lector de metadatos: cuenta
>   días por nombre de archivo (`coverage_method=filename_estimate`), sin abrir
>   contenido — no valida modo ni frescura. Sirve para inspeccionar restos en disco.
>
> **El cache que importa es el Cribado Nautilus** (`build_cache_nautilus.py`, ver
> "Comandos Útiles" y `docs/NAUTILUS_BACKTESTER_USAGE.md`). Si estás buscando
> "el cache", es ese.

### Propiedades del formato (solo para lo que ya haya en disco)

- Un archivo por día UTC: `data/indicator_cache/btcusdt_precise/YYYY-MM-DD.pkl.gz`. Vive hasta que lo borres. Nadie lo produce ni lo lee más.
- **Cross-day importaba (CRÍTICO):** los indicators acumulaban history entre días. Un cache construido día-por-día de forma independiente rompía fidelidad en silencio; por eso el único modo aceptable de producirlo era un replay **continuo** sobre el rango.
- Tamaño: ~3-7 MB/día. 6 meses → ~900 MB.
- **Queda inválido** si tocás `backend/indicators/*` (el `code_hash` deja de matchear y emite warning). Cambiar YAMLs, capital, leverage, fees o reiniciar el supervisor **no** lo invalidan.

### Limitaciones (históricas)

- Solo modo `precise` (era enforced en `run_backtest.py`).
- Solo BTCUSDT (multi-symbol no implementado).

### Documentación completa

Detalles de arquitectura, APIs Python (Capa 1/2/3), tests de fidelity y troubleshooting en [`docs/archive/INDICATOR_CACHE.md`](docs/archive/INDICATOR_CACHE.md) (ARCHIVADO — legacy).

---

## Limitaciones Conocidas

- **Nautilus (canónico) corre el Módulo 3.2 Depth PARCIALMENTE** — DOM/WALLS/STACKING/EXHAUSTION (bucketed $100) y LAYERING/PULLING/SPOOFING/FLIPPING/LTHT/PASSIVE/PAY/REFRESHING sobre L2 crudo están portados con trust tier SCREENING-only (nunca VALIDATED/paper/real; no confundir este tier con ejecución). Cribado no tiene feed depth y las rechaza fail-closed antes de cargar cache; estas estrategias requieren fresh Replay Nautilus. El carril P1.3 existente es EXPERIMENTAL de sensibilidad, tampoco concede promoción y sigue pendiente la calibrated book/queue/fill fidelity. Además existen 3.0 General + 3.1 OrderFlow + 3.3 Technical (27 actores canónicos). Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement/Refreshing tienen 9/8/7/12/5/7/3 claves explícitas y cobertura `partial`, no `ready`; live los rechaza con exit 2 incluso con el override exclusivo de Layering. `lthttf_*` y la validación live empírica siguen pendientes. Refreshing tiene una API privada de observación, no un launcher ni ejecución live. La prueba de entrega Replay usa callbacks nativos sintéticos, no ejecuta la estrategia YAML ni certifica PnL. El despacho live de Layering se probó con loop asyncio real y dobles de nodo/actor; el wiring real sólo se inspeccionó estáticamente. No hay prueba de arranque nativo de TradingNode ni paridad empírica live/cross-stream. Ver `docs/NAUTILUS_RAW_DEPTH_REPLAY.md` y `docs/BACKTEST_INDICATOR_TIERS.md`.
- **Cribado (cache Nautilus):** solo modo `precise`, solo BTCUSDT, y su PnL/WR no es confiable (usar solo para señales).
- **Funding de perps modelado por defecto — v1 bar-close accrual, SOLO carril native (`nautilus_trade_fill`).** `_accrue_funding` (en `YAMLSignalStrategy.on_bar`, DESPUÉS del exit loop y ANTES de `_check_liquidation`) detecta cruces del grid de 8h (00:00/08:00/16:00 UTC) y acredita `accrued_funding` sobre quien tenga la posición (open trade / stash / stamp intrabar — discriminador estructural, nunca reason strings) usando `bar.close` como proxy de mark-price (mismo proxy documentado del halt de liquidación) y la cantidad LIVE (`remaining_quantity` si hay partial, nunca `entry_quantity` durante un TP1 diferido). Se foldea a `pnl_net`/equity SOLO al cierre terminal (close normal, liquidación, o EOD-open vía `unscored_open_funding` en `reconcile_three_way`) — nunca muta equity mid-hold. Tabla `data/btcusdt/funding_rate/funding_rates.json` (gitignored, fetch manual con `scripts/download_funding_history.py --from 2025-01-01`); sin tabla provista → fail-soft INFO, `funding_modeled: false` (nunca CRITICAL — es el estado esperado en un clone fresco). `pnl_gross` se mantiene price-only (funding se resta de vuelta); métrica `total_funding` cruza contra el contador de estrategia. Carriles compat (`TradeSimulator`) y live/paper/real **NO modelan funding** (el venue real sí lo cobra en paper/testnet/real — esto es solo backtest). Flag `--no-funding-settlement` (rollback/debug, default ON cuando hay tabla). Ver `openspec/changes/archive/2026-07-12-nautilus-funding-settlement/design.md`, `docs/NAUTILUS_BACKTESTER_USAGE.md`.
- **Liquidation halt por maintenance-margin — v1 bar-close, SOLO carril native (`nautilus_trade_fill`).** `YAMLSignalStrategy.on_bar` (5m) fuerza el close al precio de liquidación cross-margin cuando, DESPUÉS del exit loop SL/TP/condition, la posición sigue abierta y el peor precio del bar (`bar.low`/`bar.high`, proxy documentado de mark-price — no hay serie mark en el backtester) cruzó `liq` (`backend_nautilus/backtest/margin_tiers.py` + tabla MMR versionada en `backend_nautilus/backtest/data/`). Es **best-effort conservador**, NO una reescritura intrabar del `SimulatedExchange` (fast-follow diferido) — dos casos residuales de ordering intrabar (TP-escape, dip de la vela de entrada) quedan sin resolver por diseño y se disclosan via el contador `breach_but_escaped` (metric-only, no toca ledger/equity), nunca silenciados. Señal evento-based `liquidation_halts` (NO reusa el flag de depleción `liquidated` — una liquidación cross deja equity residual > 0). Carril compat (`TradeSimulator`) sin halt (fast-follow separado). Flag `--no-liquidation-halt` (rollback/debug, default ON). **Tabla MMR verificada contra el schedule LIVE de Binance USDT-M el 2026-09-02 (Rules Last Update Time: 2025/08/18 23:36); Binance puede revisar tiers, así que revalidarla antes de confiar resultados con leverage alto o notional grande** (ver `openspec/changes/archive/2026-07-12-nautilus-liquidation-halt/design.md`, `docs/NAUTILUS_BACKTESTER_USAGE.md`).
- **Slippage/haircut de fills — modelo FLAT por leg, mismo `slippage_pct` para todo `exit_reason` (fidelity gap conocido, BLOQUEADO en data real).** El haircut de ejecución (`backend_nautilus/backtest/metrics.py`, `execution_haircut`) aplica un `slip_frac` uniforme por leg de salida **sin importar el `exit_reason`**: un `stop_loss` market-triggered (que persigue precio y es gap-through prone en mercados rápidos) se costea IDÉNTICO a un `take_profit_1/2` LIMIT pasivo (que además fillea optimista 100%-on-touch sin modelo de cola). Consecuencia: **infravalora las estrategias SL-heavy** relativo a las TP-heavy. Tanto el fix (tabla de bps por `exit_reason` derivada del adverse-p95 medido, con SL/stop-market cargando el peor bps del grupo) como el propio default flat (`--slippage-pct`, 2 bps roundtrip) están **BLOQUEADOS en data de fills reales (N=0)** — no se inventan números: calibrar desde `scripts/compare_fills_vs_backtest.py` cuando haya sesiones paper/testnet reales. Ver el docstring `M4 (fill-fidelity R2)` / `R4` en `backend_nautilus/backtest/metrics.py`.
- **Monte Carlo Campaign:** gate opt-in después de sensibilidad; usa ambos Replay IS y no habilita trading. El stress de funding no se aplica sin exposición por trade verificable (backlog B14); si se declara sin esa evidencia resulta INCONCLUSIVE. Ver `docs/CAMPAIGN_PIPELINE.md`.
- **Campaign Governance Layer (`backend_nautilus/campaign/`)** — Campaign exige que Replay y WFO pasen con ambos modelos de exit (native y `--legacy-bar-exits`); el par dual no agrega trials al costo de búsqueda. Candidate evidence and `APPROVED_FOR_REAL` remain read-only proof, never an arming path. `logs/mainnet_evidence.json` is a legacy aggregate and cannot prove a minted candidate/YAML. Reporting re-hashes candidate artifacts and resolves the exact approval links; it refuses on drift, broken links, or non-re-derivable evidence. Mainnet still requires its separate manual, fail-closed gate chain.
- (Legacy, RETIRADO) El motor legacy ya no ejecuta backtests: HTTP 410 en run/cancel, exit 2 en CLI, engine borrado del repo. Sus modos `fast`/`precise`/`full` y su Indicator Stream Cache solo existen como referencia histórica. El DepthHFRecorder sigue vivo para acumulación/monitoreo.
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

**Operación y Generator:** [runbook](docs/OPERATIONS_RUNBOOK.md) · [ensayo Data/Lab](docs/RTB_FLOW_DATA_LAB_REHEARSAL.md) · [ADR-0015](docs/ADR/ADR-0015-rtb-flow-data-lab-split.md) · [Plan maestro V3](docs/RTB_FLOW_LLM_GENERATOR_PLAN_MAESTRO_CONSOLIDADO_V3.md) · [acciones](docs/GENERATOR_CANDIDATE_ACTIONS.md) · [comparación](docs/GENERATOR_COMPARISON.md) · [recuperación Replay](docs/GENERATOR_REPLAY_RECOVERY.md) · [evaluaciones](docs/generator_evals/).

**Motor Nautilus (canónico) — leer ANTES de tocar backtest/live:**

| Archivo | Cuándo leerlo |
|---------|---------------|
| [`docs/NAUTILUS_BACKTESTER_USAGE.md`](docs/NAUTILUS_BACKTESTER_USAGE.md) | **Operar el backtester Nautilus**: CLI, API/UI, cache modes (Cribado), benchmark de screening, verificación de paridad. Fuente operativa #1 |
| [`docs/NAUTILUS_STATUS.md`](docs/NAUTILUS_STATUS.md) | **Estado real de la migración**: matriz de componentes, roadmap por fases, fidelity gates, criterios de "migration complete". Fuente de verdad única (fusiona los 3 viejos status docs) |
| [`docs/STRATEGY_PROMOTION_WORKFLOW.md`](docs/STRATEGY_PROMOTION_WORKFLOW.md) | Ladder de promoción: backtest → Cribado → paper → testnet → real. Gates y blockers de cada paso |
| [`docs/REAL_OPERATION_GUIDE.md`](docs/REAL_OPERATION_GUIDE.md) | **Guía del operador para operar en real (español)**: antes de armar, dry run y arming, alertas, parar/desarmar, rechazos y límites |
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
| [`docs/BACKTEST_INDICATOR_TIERS.md`](docs/BACKTEST_INDICATOR_TIERS.md) | **Qué indicadores podés usar en YAMLs HOY**: `liq_*` está portado a Nautilus (145 keys) pero depende de forceOrder grabado; sin data publica `None`; DOM/WALLS/STACKING/EXHAUSTION y Layering/Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement/Refreshing son SCREENING-only; los siete nuevos sólo Replay, bloqueados en live; lthttf_* sigue pendientes. Cómo regenerar la cobertura empírica |
| [`docs/archive/INDICATOR_CACHE.md`](docs/archive/INDICATOR_CACHE.md) | **(ARCHIVADO — legacy)** Indicator Stream Cache del motor `backend/` (Capa 1/2/3). El cache canónico para hunt de edge es el **Cribado Nautilus** → ver `docs/NAUTILUS_BACKTESTER_USAGE.md` |
| [`docs/PLAYWRIGHT_VISUAL_TESTING.md`](docs/PLAYWRIGHT_VISUAL_TESTING.md) | Testing visual del frontend Nautilus con Playwright |
| [`docs/AI_MODULE.md`](docs/AI_MODULE.md) | AI Analysis Engine: arquitectura, endpoints, protocolo de 5 pasos, **horizonte swing** (banda de ruido del DOM, pisos de peso, muros persistentes 168h) |
| [`docs/SETUP_PROBABILITY_ENGINE.md`](docs/SETUP_PROBABILITY_ENGINE.md) | **Guía completa del Setup Probability Engine** (estudios A-F, cálculo P̂/N/CI Wilson, probabilidad dinámica/secuencial, lectura de la UI, uso práctico) — books de probabilidad condicional solo-investigación, aislado del Motor de Señales; NUNCA alimenta señales/bots |
| [`docs/LLM_GENERATOR.md`](docs/LLM_GENERATOR.md) | LLM Generator v2: pipeline semántico, arquetipos, catálogos, validación R01-R08+RA01, CLI |
| [`docs/LLM_MAINTENANCE.md`](docs/LLM_MAINTENANCE.md) | Mantenimiento del LLM Generator |
| [`docs/ORDER_FLOW_SNAPSHOT.md`](docs/ORDER_FLOW_SNAPSHOT.md) | Panel ORDER FLOW SNAPSHOT: fuentes por fila, registry keys, flujo de datos, badge de freshness |
| [`docs/SIGNAL_HISTORY.md`](docs/SIGNAL_HISTORY.md) | Panel HISTÓRICO DE SEÑALES: flujo, signalsCatalog (~170 detectores), signalsStore, componente removido SignalHistoryTable |
| [`docs/ADR/`](docs/ADR/) | Architecture Decision Records. Clave: **ADR-0006** (throttle WallActor/StackingActor corta antes del tracker — desviación SCREENING), **ADR-0008** (sonda BLOQUEADA del clear-timing de `_current_position`), **ADR-0009** (native intrabar bracket exits — SHIPPED, default backtest; el que citar para brackets), **ADR-0010** (arquitectura de dos motores Legacy vs Nautilus canónico), **ADR-0011** (fallback bucketed de `refreshing_*` en `None`; actor raw y observación privada separados, sin ejecución live), passive-levels, footprint lifecycle, pipeline LLM v2 semantic |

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
