# Migración a NautilusTrader — Documento Maestro

**Proyecto:** RTB-Flow v1.0 (RamTraderBook Flow)
**Branch:** `migrate/nautilus` (worktree en `C:\Users\ramir\Desktop\RTB-Flow-nautilus`)
**Inicio:** 2026-05-19
**Última actualización:** 2026-05-20
**Estado:** Fase 2 tick-based COMPLETA (19 indicadores portados); restan solo forward-only (Funding/NetPositions/liquidations). Próximo: Fase 3.

---

## 1. Resumen ejecutivo

Estamos migrando el motor de **backtesting y ejecución** de RTB-Flow desde una implementación propia en Python puro hacia **NautilusTrader** (núcleo en Rust + bindings Python, 7+ años de desarrollo institucional). Conservamos todo lo que tiene valor único y propio (indicadores de Order Flow, AI Analysis Engine, frontend, sintaxis de estrategias YAML, catálogo del LLM Generator) y reemplazamos la infraestructura "commodity" (matching engine, replay, reconexiones WS) por la de Nautilus, que es determinística por arquitectura y garantiza paridad backtest↔live.

El objetivo del proyecto NO cambia: **encontrar estrategias rentables y operarlas con dinero real**. La migración elimina la mayor amenaza a ese objetivo: que el backtester mienta respecto a cómo se comportará una estrategia en vivo.

---

## 2. El problema — cómo estaba el sistema viejo

El backtester propio de RTB-Flow tenía disciplina de fidelity (sim-time único, helper `_now_ms()`, tests de determinismo), pero arrastraba problemas estructurales que no se resuelven con disciplina:

### 2.1 Sin matching engine real
`TradeSimulator` (backend/backtest/simulator.py) era un **tracker puro de PnL**: los fills se hacían al precio del trade ± un `slippage_pct` fijo. No había:
- Llenado contra el order book real (partial fills, profundidad consumida nivel por nivel).
- Modelo de latencia (en scalping, 50-200ms se comen el edge).
- Simulación de funding rate (en perps con holds largos, mueve el PnL 0.5-1%/día).
- Prioridad de cola maker/taker.

Una estrategia que rendía en backtest con `slippage_pct=0.02` podía ser breakeven o negativa en real, y no había forma de saberlo.

### 2.2 Determinismo y fidelity solo "por convención"
El determinismo dependía de seguir reglas (no usar wall-clock, etc.) verificadas con tests. Funciona, pero es frágil: cualquier `time.time()` colado en el lugar equivocado rompe la reproducibilidad.

### 2.3 Bugs de continuidad histórica
Indicadores acumulativos (percentiles, zscore, VWAP semanal) sufrían bugs por la arquitectura de **cache en chunks con "stitch"**: el estado se reconstruía por tramos y cualquier desalineación rompía la ventana acumulada.

### 2.4 Reconexiones WS frágiles
Las desconexiones recurrentes de Binance se manejaban con lógica propia de reconexión + manejo de sequence numbers, con bugs.

### 2.5 Bugs latentes descubiertos durante la migración
La propia migración destapó problemas que estaban ocultos en el sistema viejo (ver sección 10).

---

## 3. La solución — NautilusTrader

### 3.1 Qué es
- **Núcleo en Rust (~67%)** + bindings Python (PyO3/Cython). El "hot path" (matching, order book, clock, MessageBus) está compilado nativo; Python solo orquesta y aloja estrategias.
- **`NautilusKernel` single-threaded actor model**: un solo thread consume y despacha mensajes vía `MessageBus`. El I/O de red corre aparte pero solo se comunica al kernel por mensajes → el kernel sigue siendo determinístico.
- **Mismo kernel en backtest, sandbox y live.** No hay un "modo backtest" con branches distintos. Es literalmente el mismo motor; solo cambian los adapters de datos y de ejecución.

### 3.2 Determinismo POR ARQUITECTURA
Single-thread + nanosecond clock + orden de eventos fijo. No depende de tests ni de disciplina — es invariante del diseño.

### 3.3 Matching engine real
- Soporta order book L1/L2/L3.
- Market orders consumen liquidez real (suben de nivel si no hay tamaño en el top).
- `FillModel` (BestPriceFillModel, OneTickSlippageFillModel, ThreeTierFillModel), `LatencyModel` (inflight queue con timestamp futuro), `FeeModel`, funding rate nativo para perps.

### 3.4 Datos Binance nativos
Adapter para Spot, USD-M Futures (perps), Coin-M. WS futures 0ms para depth. Reconstrucción de book con snapshot + buffered deltas + manejo de sequence. Histórico vía `ParquetDataCatalog`.

---

## 4. Qué conservamos vs qué reemplazamos

### Conservamos (valor propio)
| Componente | Estado |
|---|---|
| Indicadores Módulos 3.0/3.1/3.2 (~13.8k LOC) | Portados como Nautilus Actors (en curso) |
| AI Analysis Engine | Intacto (independiente del motor) |
| Frontend React (tablas, DOM, Order Flow Snapshot, Signal History) | Se conserva vía adapter (Fase 4) |
| Sintaxis de estrategias YAML | Conservada; se reescribe el intérprete (Fase 3) |
| Catálogo semántico del LLM Generator | Las keys de indicadores se mantienen |
| DepthHFRecorder / DepthRecorder | Conservados |

### Reemplazamos (commodity)
| Componente viejo | Reemplazo Nautilus |
|---|---|
| `backend/backtest/replay.py` | `BacktestEngine` + `SimulatedExchange` |
| `backend/backtest/simulator.py` | `OrderMatchingEngine` + `FillModel` + `LatencyModel` |
| `backend/binance/ws_manager.py` | `BinanceFuturesDataClient` |
| `IndicatorScheduler` (polling 2s) | Event-driven nativo de Nautilus |
| Cache en chunks con stitch | Event stream continuo (sin bug de continuidad) |

---

## 5. Beneficios concretos de Nautilus

- Matching engine L2/L3 contra book real (partial fills, impacto de profundidad).
- `LatencyModel` configurable — crítico para scalping.
- Funding rate nativo para perps.
- Reconexiones WS battle-tested con manejo de sequence + resync.
- Paper trading con fidelity garantizada (mismo kernel).
- Backtest paralelo (multi-instrument, multi-strategy).
- Determinismo por construcción (nanosecond clock + single-thread).
- **Módulo 3.3 (futuro):** indicadores técnicos nativos de Nautilus (ATR, ADX, RSI, EMAs, BB, MACD, Stochastic, Donchian, Keltner, etc.) sin código propio que mantener.

---

## 6. Estrategia git (INVIOLABLE)

- **NO repo nuevo.** Branch larga `migrate/nautilus` + git worktree separado en `C:\Users\ramir\Desktop\RTB-Flow-nautilus`.
- **Master sigue corriendo** el supervisor 24/7 (recolecta depth + AI module) sin interferencia, en paralelo, en su propio worktree.
- Commits de migración van SOLO a `migrate/nautilus`, nunca directo a master.
- `data/`, `results/`, `logs/` son gitignored y compartidos vía path absoluto entre ambos worktrees.

### Regla de cut-over (CRÍTICA)
El merge de `migrate/nautilus` a master SOLO sucede cuando:
1. Fase 4 esté completa (frontend reconectado vía adapter), Y
2. Se corra un backtest A/B sobre los mismos datos en ambos sistemas, Y
3. La paridad numérica sea OK.

Si la paridad falla → master queda intacto, se sigue trabajando el branch. **Master NUNCA se rompe durante la migración.**

### Disciplina de código nuevo
Todo el código Nautilus vive en `backend_nautilus/` (paralelo a `backend/`). En el cut-over, el swap es trivial (renombrar). En toda la cadena se verifica `git diff master -- backend/` vacío.

---

## 7. Plan de fases

| Fase | Descripción | Estado |
|------|-------------|--------|
| Fase 0 | PoC instalación Nautilus + carga de parquets existentes | ✅ |
| Fase 1 | Indicador piloto (CVD) con A/B paridad | ✅ |
| Fase 2 | Portar Módulos 3.0 + 3.1 (~21 indicadores) en lotes | ✅ Tick-based (19); forward-only pendiente |
| Fase 3 | Reescribir intérprete YAML como Nautilus Strategy | 🔄 3a (señales) ✅ + 3b (trades) ✅ paridad probada; falta 3c (matching real = mejora) |
| Fase 4 | Adapter frontend (PublisherActor + FastAPI) | ⏳ |
| CUT-OVER | Backtest A/B paridad viejo vs nuevo → merge a master | ⏳ |
| Fase 5 | Portar Módulo 3.2 (Depth) + BookTracker | ⏳ |
| Fase 6 | Paper trading + Live con Nautilus | ⏳ |
| Módulo 3.3 | Indicadores técnicos nativos de Nautilus | ⏳ |

**Estimación total:** ~3 meses de trabajo enfocado.

### Metodología
Cada lote/fase corre un ciclo SDD completo (explore → propose → spec → design → tasks → apply → verify → archive) con sub-agentes especializados. El orquestador (Opus) coordina; sub-agentes (Sonnet/Haiku) ejecutan. Artefactos en `openspec/` + engram (modo hybrid).

---

## 8. Avance del trabajo

### Fase 0 — PoC ✅
Nautilus 1.227.0 instala limpio en Windows + Python 3.14 (binary wheel, sin Rust/conda/WSL). Throughput ~212k ticks/s → 69 días de data en ~87s de raw replay. Stack completo (install → convert → catalog → backtest) validado. Scripts reproducibles en `poc/`.

### Fase 1 — CVD piloto ✅
Estableció el patrón: copiar Calculator verbatim → envolver en un Nautilus `Actor` → A/B paridad byte-exact (synthetic + real-day < 1e-9). 16 tareas, todas las keys byte-exact.

### Fase 2 — Lotes (en curso)

**15 indicadores portados** con paridad byte-exact y master intacto:

| Lote | Indicadores | Estado |
|------|-------------|--------|
| Lote 1 | Delta, Aggressive, VolumeAnalyzer, TradeActivity | ✅ |
| Lote 2 | OHLCV, BarStats, OpenInterest (+ helper OILookup) | ✅ |
| Lote 3 | Imbalance, Absorption, Trapped, Sweep | ✅ |
| Lote 4a | VWAP, PriceLevels, Footprint (+ helper aggregate_klines_1d) | ✅ |
| Lote 4b | VolumeProfile, VwapMultiperiod (+ helper aggregate_klines genérico) | ✅ |
| Lote 5 | LevelRejection (cross-read), OISignals | ✅ |
| (Fase 1) | CVD | ✅ |

Total con CVD: **19 indicadores**, suite completa (~131 tests) en verde. Fase 2 tick-based completa.

**Forward-only pendientes** (sin data histórica con overlap para parity): Funding, NetPositions, liquidations. Requieren grabación live para acumular data antes de portar con paridad.

---

## 9. Pendiente

### Fase 2 — solo forward-only restante
- **Forward recording**: Funding, NetPositions, liquidations (ver sección 10). Sin data histórica con overlap para parity. NO bloquean Fase 3.

### Fases siguientes
- Fase 3: intérprete YAML (convergence + market_mode + exit_manager) como Nautilus Strategy.
- Fase 4: adapter frontend.
- CUT-OVER: A/B paridad → merge.
- Fase 5: Módulo 3.2 (Depth) + BookTracker.
- Fase 6: paper + live.
- Módulo 3.3: indicadores técnicos nativos.

---

## 10. Hallazgos importantes durante la migración

### 10.1 Bug latente: el backtester viejo no alimentaba OI a BarStats
El backtester viejo nunca alimentaba OITracker en backtest → `oi_change`/`avg_oi_change` de BarStats eran **0.0 constante** en TODOS los backtests históricos (en live sí se alimentaba). Cualquier estrategia que dependiera de esos campos tenía backtests comprometidos. **Acción pendiente: auditar YAMLs que usen `avg_oi_change`/`oi_change`.** Esta es exactamente la divergencia backtest↔live que la migración elimina.

### 10.2 Datos no backfilleables (Funding, NetPositions)
- **NetPositions**: paridad real-day imposible — Binance retiene `topLongShortPositionRatio` solo 30 días, no se puede backfillear Ene-Mar 2026. Solo grabación forward (live) lo resuelve.
- **Funding**: sin data histórica aún, pero Binance guarda `fundingRate` largo → backfill factible.
Ambos diferidos a grabación forward.

### 10.3 Bugs de fidelity pre-existentes en master (a corregir)
- `net_positions.py:163` usa `time.time()` (wall-clock leak).
- `funding.py:55` usa `datetime.now()` (wall-clock leak).
- `trapped.py:188`, `sweep.py:214`, `sweep.py:298` tienen fallbacks `time.time()` (neutralizados en las copias porque el Actor siempre inyecta sim-time, pero el código de master sigue con el bug).

---

## 11. Patrones técnicos establecidos

- **Actor + Calculator copiado verbatim**: la lógica de cálculo se copia sin cambios (solo se desacoplan imports de `backend.config`/logger/REST). El Actor es "glue" fino. Cualquier divergencia de paridad es un bug del glue, no de la matemática.
- **Granularidad híbrida**: un Actor por Calculator por default; se fusionan solo cuando hay lectura cross-calc intra-bar (ej: `GeneralAccumulatorsActor` = Volume + TradeActivity por el `vol_divergence`).
- **`BaseAccumulatorActor`**: clase base que centraliza warmup/resampler + reset diario opt-in (mitigación de copy-drift). Heredan CVD/Delta/General; los standalone (Aggressive, detectores OF, price/levels) no.
- **Throttle por sim-time**: SweepActor publica desde `on_trade_tick` con throttle de 250ms sim-time (espeja `TRADE_PUBLISH_THROTTLE_S=0.25`). Patrón canónico para indicadores tick-driven de alta frecuencia.
- **Disciplina wall-clock**: las copias mantienen el fallback `time.time()` como dead code; el Actor siempre inyecta sim-time; un test monkeypatch (`time.time`→raise) sobre ventana ≥36h de cruce de día lo prueba.
- **Helpers de seed compartidos**: `OILookup` (OI) y `aggregate_klines_1d` (klines 1m→1D). Tanto el old-calc de referencia como el Actor nuevo seedean del MISMO helper → paridad por construcción.
- **Resiliencia operativa**: checkpoints de engram por fase (sobreviven cortes de crédito de sub-agentes), disciplina de path absoluto + `git rev-parse` check (evita escribir en master), verify inline cuando los sub-agentes mueren.

---

## 12. Deuda técnica / carry-forward

1. **Auditar YAMLs** que usen `avg_oi_change`/`oi_change` (backtests viejos comprometidos por bug 10.1).
2. **Forward recording** para Funding + top-trader-ratio (habilitar paridad futura de Funding/NetPositions).
3. **Fix de bugs fidelity en master** (net_positions:163, funding:55, trapped:188, sweep:214, sweep:298) — eventual, fuera de la migración para no romper la regla no-tocar-master.
4. **Perf real dentro del BacktestEngine** (los tests miden el calc-floor, no el pipeline completo Rust).
5. **CI lint de copy-drift** (detectar si un Calculator copiado diverge de master).
6. **strict_warmup config knob** (Fase 6, live).

---

## Apéndice — Indicadores portados (15)

CVD · Delta · Aggressive · VolumeAnalyzer · TradeActivity · OHLCV · BarStats · OpenInterest · Imbalance · Absorption · Trapped · Sweep · VWAP · PriceLevels · Footprint

**Restantes (~6):** volume_profile · vwap_multiperiod · level_rejection · oi_signals · liquidations · (Funding/NetPositions forward)
