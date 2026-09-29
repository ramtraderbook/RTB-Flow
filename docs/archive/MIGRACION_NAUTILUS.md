# Migración a NautilusTrader — Documento Maestro

**Proyecto:** RTB-Flow v1.0 (RamTraderBook Flow)
**Branch original:** `migrate/nautilus` (worktree en `C:\Users\ramir\Desktop\RTB-Flow-nautilus`)
**Inicio:** 2026-05-19
**Última actualización:** 2026-05-26
**Estado histórico al 2026-05-26:** **FASE 6.1a + 6.1b LIVE COMPLETADAS** — TradingNode live + FreshnessTracker + OI REST polling corriendo.
**Estado actual:** documento histórico/superseded para operación actual; ver fuentes actuales abajo.
**Módulo 3.3 completado** — 115 indicadores técnicos built-in en 5 TFs.
Próximos históricos: Fase 6.1b (PublisherActor → frontend live feed), Fase 6.1d (matching engine real — ver deuda técnica).

> **Documento histórico / superseded (2026-06-06):** Este archivo conserva el contexto de la migración original. No es la fuente actual para operar el backtester Nautilus, cache Nautilus-native, API/UI `cache_mode` ni benchmark de screening.
>
> Fuentes actuales:
> - Uso operativo, cache modes y benchmark: `docs/NAUTILUS_BACKTESTER_USAGE.md`
> - Estado real de migración y blockers: `docs/NAUTILUS_COMPLETION_PLAN.md`
> - Roadmap vivo: `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
>
> Las secciones antiguas pueden mencionar estados como “sin indicator cache” o frontend diferido; tratarlas como historia salvo que coincidan con las fuentes actuales anteriores.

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

## 6. Estado del cut-over (actualizado 2026-05-26)

### Soft cut-over completado

El merge de `migrate/nautilus` a master se realizó con `backend_nautilus/` coexistiendo
junto a `backend/`. Ambos módulos están en master. El viejo backtester (`backend/`) sigue
funcionando; el nuevo (`backend_nautilus/`) está disponible vía CLI separado.

**No se hizo el swap final (renombrar `backend_nautilus/` → `backend/`)** porque:
1. Fase 4 (frontend adapter vía PublisherActor + FastAPI) está diferida.
2. El supervisor 24/7 y el AI Module dependen de `backend/` — un swap requiere
   prueba en paper trading antes de hacerlo en producción.

### Decisión: Fase 4 diferida

El usuario decidió mantener el estado "dos motores coexistiendo" como estado operativo
estable. Fase 4 se retoma cuando sea necesario reconectar el frontend al motor nuevo.

### Estrategia git (INVIOLABLE)
- `backend/` — motor viejo, NO modificar (congelado como referencia A/B).
- `backend_nautilus/` — motor nuevo, se extiende con nuevas fases.
- Nuevos archivos bajo `scripts/`, `docs/`, `backend_nautilus/` — sí se agregan a master.
- `data/`, `results/`, `logs/` — gitignored y compartidos entre worktrees.

---

## 7. Plan de fases

| Fase | Descripción | Estado |
|------|-------------|--------|
| Fase 0 | PoC instalación Nautilus + carga de parquets existentes | ✅ |
| Fase 1 | Indicador piloto (CVD) con A/B paridad | ✅ |
| Fase 2 | Portar Módulos 3.0 + 3.1 (~21 indicadores) en lotes | ✅ Tick-based (19); forward-only diferido |
| Fase 3a | Reescribir intérprete YAML como Nautilus Strategy — señales | ✅ 0% mismatch |
| Fase 3b | Trades + exits (position gate + ExitManager) | ✅ per-strategy probado |
| Fase 3c | Matching engine real (LOB, partial fills, latency) | ⏳ Mejora diferida |
| **CLI Nautilus** | `scripts/run_backtest_nautilus.py` — single-strategy precise | ✅ Construido |
| SOFT CUT-OVER | `backend_nautilus/` mergeado a master — dos motores coexisten | ✅ |
| **Fase 4a** | **Backtester Nautilus desde el frontend (panel + API)** | **✅ Construido** |
| Fase 4b | Adapter live (PublisherActor → frontend WS) | ⏳ Diferida (6.1b) |
| Fase 5 | Portar Módulo 3.2 (Depth) + BookTracker | ⏳ |
| **Fase 6.1a** | **TradingNode live — 19 Actors + paper fills continuo** | **✅ Construido** |
| Fase 6.1b | PublisherActor → frontend live feed (WS/REST) | ⏳ |
| Fase 6.1c | OI REST polling live (deuda técnica) | ⏳ |
| Fase 6.2 | Órdenes reales (BinanceLiveExecClient) | ⏳ |
| Módulo 3.3 | Indicadores técnicos nativos de Nautilus (115 keys: ATR, RSI, BB, MACD, EMA/SMA/WMA, Stoch, Donchian, Keltner, ROC, DMI) | ✅ |

### Cómo usar el live paper trading (Fase 6.1a)

`scripts/run_live_nautilus.py` arranca un TradingNode de Nautilus con 19 Actors y la
YAMLSignalStrategy corriendo continuamente sobre data live de Binance Futures.
(Pre-nautilus-paper-native-same-path: fills simulados por TradeSimulator (paper). )
Post-cutover (nautilus-paper-native-same-path): paper usa nautilus_trade_fill nativo (Sandbox/SimulatedExchange, mismo path que backtest); TradeSimulator es legacy/compat-only para regresión de backtest. Sin órdenes reales a Binance (a menos --testnet-exec).

```bash
# Live mainnet — solo market data (sin API key, funciona igual para datos)
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_live_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity

# Con testnet (requiere keys en BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET)
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_live_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --testnet

# Capital y leverage custom
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_live_nautilus.py \
    --strategy momentum_long \
    --capital 1000 --leverage 10
```

Stop con Ctrl+C. El paper state (capital, posición) se guarda en `logs/live_paper_state.json`.

**Limitaciones de Fase 6.1a:**
- OI indicators: seed-only desde parquet. No hay polling REST en vivo (deuda 6.1c).
- FreshnessTracker: None (sin invalidación por freshness de stream). Deuda 6.1c.
- Sin frontend live feed: los indicadores no se publican al frontend en tiempo real. Deuda 6.1b.

### Cómo usar el backtester Nautilus ahora

Para un backtest preciso de una estrategia concreta, usar el CLI:

```bash
# Desde el root del proyecto, con el venv correcto
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 --to 2026-03-10

# Con detalles
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy momentum_long \
    --from 2026-02-01 --to 2026-03-31 \
    --capital 1000 --leverage 5 --verbose
```

Ver referencia completa: [`docs/NAUTILUS_BACKTESTER_USAGE.md`](NAUTILUS_BACKTESTER_USAGE.md)

### Limitaciones actuales

1. **Solo modo `precise`** — aggTrades tick-by-tick. fast (klines) y full (depth) no soportados.
2. **Single-strategy** — no hay `--strategy all`. Multi-strategy concurrent es deuda técnica
   (divergencia en arranque de sesión documentada; el caso de uso real es per-strategy isolated).
3. **Slippage fijo** — como el viejo backtester. Matching engine real (Fase 3c) diferido.
4. **Histórico — cache Nautilus:** al 2026-05-26 este documento decía que Nautilus no tenía indicator cache. Ese estado fue superseded. Para el contrato actual de Nautilus-native cache (`SCREENING`), legacy bridge y validación fresh replay, ver `docs/NAUTILUS_BACKTESTER_USAGE.md`.
5. **Histórico — frontend/API:** las notas antiguas de Fase 4/frontend pueden estar superseded. Para el estado actual de API/UI `cache_mode` y blockers vivos, ver `docs/NAUTILUS_COMPLETION_PLAN.md`.

### Metodología SDD
Cada lote/fase corre un ciclo SDD completo (explore → propose → spec → design → tasks → apply → verify → archive) con sub-agentes especializados. El orquestador (Opus) coordina; sub-agentes (Sonnet/Haiku) ejecutan. Artefactos en `openspec/` + engram (modo hybrid).

---

## 8. Avance del trabajo

### Fase 0 — PoC ✅
Nautilus 1.227.0 instala limpio en Windows + Python 3.14 (binary wheel, sin Rust/conda/WSL). Throughput ~212k ticks/s → 69 días de data en ~87s de raw replay. Stack completo (install → convert → catalog → backtest) validado. Scripts reproducibles en `poc/`.

### Fase 1 — CVD piloto ✅
Estableció el patrón: copiar Calculator verbatim → envolver en un Nautilus `Actor` → A/B paridad byte-exact (synthetic + real-day < 1e-9). 16 tareas, todas las keys byte-exact.

### Fase 2 — Lotes (en curso)

**19 indicadores portados** con paridad byte-exact:

| Lote | Indicadores | Estado |
|------|-------------|--------|
| Fase 1 | CVD | ✅ |
| Lote 1 | Delta, Aggressive, VolumeAnalyzer, TradeActivity | ✅ |
| Lote 2 | OHLCV, BarStats, OpenInterest (+ helper OILookup) | ✅ |
| Lote 3 | Imbalance, Absorption, Trapped, Sweep | ✅ |
| Lote 4a | VWAP, PriceLevels, Footprint (+ helper aggregate_klines_1d) | ✅ |
| Lote 4b | VolumeProfile, VwapMultiperiod (+ helper aggregate_klines genérico) | ✅ |
| Lote 5 | LevelRejection (cross-read), OISignals | ✅ |

Total: **19 indicadores**, suite ~131 tests en verde. Fase 2 tick-based completa.

**Forward-only diferidos:** Funding, NetPositions, liquidations (sin data histórica con overlap).

### Fase 3 — completa

| Sub-fase | Estado |
|---|---|
| Fase 3a — YAMLSignalStrategy (señales solamente) | ✅ 0% mismatch vs master |
| Fase 3b — TradeSimulator + ExitManager + position gate | ✅ per-strategy probado |
| Fase 3c — matching engine real (LOB, latency, partial fills) | ⏳ mejora diferida |

### CLI Nautilus — construido

- `scripts/run_backtest_nautilus.py` — single-strategy, modo precise.
- `backend_nautilus/backtest/engine_runner.py` — wireup compartido (CLI + harnesses A/B).
- `backend_nautilus/tests/test_run_backtest_nautilus.py` — smoke + end-to-end tests.
- `docs/NAUTILUS_BACKTESTER_USAGE.md` — referencia de uso completa.

**Forward-only diferidos:** Funding, NetPositions, liquidations (sin data histórica con overlap).

---

## 9. Pendiente

### Siguiente prioridad
- **Usar el CLI** para hunting de edge — `scripts/run_backtest_nautilus.py`.
- **Fase 4** (frontend adapter) — cuando se decida reconectar el frontend al motor nuevo.
- **Fase 5** (Módulo 3.2 depth) — cuando se necesite depth en backtests.
- **Fase 6** (paper + live) — requiere Fases 4+5 completadas.
- **Fase 3c** (matching engine real) — mejora incremental, puede ir en cualquier momento.

### Deuda técnica
- **Multi-strategy concurrent** — divergencia en arranque de sesión documentada. Revisitar si se necesita portfolio simulation.
- **Histórico — indicator cache + Generator** — superseded (2026-06). Generator usa Cribado Nautilus por default (`use_nautilus=True`, commit `ed2ed5b`); mass batch vía `nautilus_batch_worker` (B3 PR1–3). Verdad actual: `docs/NAUTILUS_STATUS.md` y `docs/NAUTILUS_BACKTESTER_USAGE.md`. Este archivo es contexto histórico solamente.
- **Forward-only indicators** — Funding, NetPositions, liquidations.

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

## Apéndice — Indicadores portados (19)

CVD · Delta · Aggressive · VolumeAnalyzer · TradeActivity · OHLCV · BarStats · OpenInterest ·
Imbalance · Absorption · Trapped · Sweep · VWAP · PriceLevels · Footprint · VolumeProfile ·
VwapMultiperiod · LevelRejection · OISignals

**Diferidos (forward-only):** Funding · NetPositions · liquidations

## Apéndice — Archivos clave del motor Nautilus

| Archivo | Descripción |
|---|---|
| `backend_nautilus/backtest/engine_runner.py` | Wireup compartido de 19 Actors + YAMLSignalStrategy |
| `backend_nautilus/backtest/config.py` | BacktestConfig dataclass |
| `backend_nautilus/backtest/metrics.py` | BacktestMetrics.calculate() |
| `backend_nautilus/backtest/simulator.py` | TradeSimulator (positions, PnL, equity) |
| `backend_nautilus/backtest/report.py` | ReportGenerator |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Strategy YAML interpreter con exits |
| `backend_nautilus/tests/_ab_capture_new.py` | Harness A/B (referencia completa del wireup) — **histórico: removido en el retiro del backtester legacy (LB-08)** |
| `backend_nautilus/tests/test_trade_parity.py` | Parity test trades Fase 3b |
| `scripts/run_backtest_nautilus.py` | **CLI — punto de entrada para el usuario** |
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | Referencia completa de uso del CLI |


---

## 13. Decommission plan + Fase 3c

### 13.1 Fase 3c — Matching engine real (DIFERIDO)

**Estado:** Diferido a Fase 6.1d+.

**Problema:** El actual `TradeSimulator` usa slippage fijo — no simula fills contra el
order book real (partial fills, profundidad nivel por nivel, latencia de cola maker/taker).
Una estrategia que rinde en backtest con `slippage_pct=0.02` puede ser breakeven o negativa
en real, y no hay forma de saberlo.

**Solución prevista:**
- Crear  — wrapper de
   +  L2_MBP.
- Exponer la misma API que  para que  no necesite cambios.
- Opt-in via flag  en 
  (default False mantiene paridad con el backtest viejo).

**Criterio de activación:** Cuando se tenga papel trading con >50 trades y quieran
evaluar si el edge detectado en backtest sobrevive con fills realistas.

**Bloqueo actual:** Requiere instrumentar un  o feed de snapshots
para alimentar  con el book durante replay. Sin eso, el matching engine
no tiene profundidad para trabajar. Fuera del scope de esta sesión.

---

### 13.2 Strategy de decommission — `backend/` (LEGACY)

> **NOTA:** `backend/` es el sistema LEGACY. `backend_nautilus/` es el canónico de aquí en adelante.

**Estado actual:**
-  permanece intacto — es el fallback de emergencia y el supervisor live actual.
- `backend_nautilus/` es el motor activo para backtesting y live paper trading.

**Plan de eliminación física (NO ejecutar hasta cumplir todos los criterios):**

| Criterio | Estado |
|---|---|
| Paper trading N semanas sin issues críticos en `backend_nautilus/` | ⏳ |
| FreshnessTracker funcionando correctamente en live (>1000 evaluaciones sin false positives) | ✅ wired |
| OI REST polling estable >24h sin errores | ✅ wired |
| Frontend live feed funcional (Fase 6.1b publicada) | ⏳ |
| LLM Generator migrado a `backend_nautilus/` o desacoplado de `backend/` | ⏳ |
| Tests de parity master vs nautilus en verde sobre 30 días de datos | ✅ (real day test) |

**Timeline orientativo:** Eliminar  físicamente recién después de **N ≥ 4 semanas**
de paper trading sin issues en el motor nuevo. No antes.

**Qué NO eliminar en la primera limpieza:**
-  — compartidas con .
-  — datos históricos compartidos.
-  — referencia independiente.
