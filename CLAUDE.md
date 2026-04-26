# RTB-Flow v1.0 — CLAUDE.md

**RTB-Flow v1.0** (RamTraderBook Flow) — Sistema de trading algorítmico basado en Order Flow y datos de Nivel 2 para BTCUSDT Perpetual Futures de Binance.

### Prioridades (en orden)

1. **Bots de trading rentables** — Objetivo principal. Todo el desarrollo debe orientarse a producir estrategias automatizadas que generen retornos consistentes.
2. **AI Analysis Engine** — Herramienta de lectura personal para Ramiro. Provee contexto macro y de mediano/largo plazo sobre el mercado. NO alimenta al Motor de Señales, NO influye en las decisiones de los bots, NO participa en la cadena de ejecución.
3. **Plataforma de visualización** — Objetivo secundario. El dashboard es una herramienta de monitoreo y debug, no el producto final.

### Dos horizontes operativos independientes

**Operativa automatizada (scalping e intradía) — PRIORIDAD ALTA:**
Los bots ejecutan operaciones de corta duración (scalping e intradía). Para tomar decisiones usan datos objetivos de todos los timeframes disponibles: desde aggTrades tick-by-tick y DOM live para el timing de entrada, hasta niveles de referencia de timeframes mayores como VWAP diario/semanal, Volume Profile diario, VPOC, VAH/VAL, OI, etc. Lo que define la operativa es el horizonte de ejecución corto, no una restricción en los datos que pueden consumir. Las decisiones de entrada, salida y gestión de riesgo las toma el Motor de Señales basándose en la convergencia directa de indicadores de los Módulos 3.0, 3.1 y 3.2. Sin intervención subjetiva ni input del Módulo AI.

**Análisis con IA (mediano y largo plazo) — COMPLEMENTARIO, SOLO LECTURA:**
El AI Analysis Engine (claude-sonnet-4-6) analiza el mercado en horizontes de semanas a meses usando indicadores acumulados, DOM 30s/SQLite y contexto macro. Su output es exclusivamente para la lectura personal de Ramiro. Este módulo es completamente independiente de la operativa automatizada.

### Reglas de desarrollo

- Si hay conflicto entre optimizar para scalping vs swing, siempre priorizar scalping.
- Las estrategias YAML (Paso 7) deben diseñarse primero para scalping (5m) e intradía (15m/1h). Swing es baja prioridad.
- El backtester debe validar primero en ventanas cortas con datos tick-by-tick (modo `precise` o `full`), no en rangos largos con klines (modo `fast`).
- Los datos de profundidad sirven a ambos horizontes: DepthHFRecorder 1s/Parquet para backtest de scalping, DepthRecorder 30s/SQLite para el Módulo AI y monitoreo live.
- El Módulo AI nunca debe conectarse al Motor de Señales ni condicionar la generación o evaluación de señales de trading.

**Propietario:** Ramiro (@ramTraderBook) — trader con ~9 años de experiencia
**Directorio raíz:** `./`
**Red Social:** https://x.com/ramTraderBook
**Telegram:** @Ramtraderbook
**Pagina Web:** https://ramtraderbook.com/

---

## Arquitectura del Sistema

```
BINANCE (WebSocket + REST)
    │
    ▼
CAPA DE DATOS (backend/binance/)
    │
    ├──→ MÓDULO 3.0 — General (VWAP, VPOC, VAH/VAL, OI, Net L/S, Volume Analysis, Trade Activity)
    ├──→ MÓDULO 3.1 — Order Flow (Delta, CVD, Absorción, Imbalance, Trapped, Sweep)
    ├──→ MÓDULO 3.2 — Profundidad (DOM, Pulling, Stacking, Walls, LTHT, Spoofing, Layering)
    │         │
    │         ├──→ DepthRecorder 30s/SQLite   (monitoreo live + AI Analysis Engine)
    │         └──→ DepthHFRecorder 1s/Parquet (acumulación para backtest modo full)
    │
    ▼
INDICATOR REGISTRY (registro unificado de ~750+ indicadores)
    │
    ▼
MOTOR DE SEÑALES (Paso 4) — Modo Mercado, Convergencia de Indicadores
    │
    ├──→ EJECUCIÓN LIVE (Paso 8, pendiente)
    └──→ BACKTESTER (Paso 5) — Replay: fast | precise | full (+Módulo 3.2)
```

**Principio fundamental:** Los módulos de indicadores y el Motor de Señales son AGNÓSTICOS al origen de datos. El mismo código funciona para trading en vivo y backtesting. Solo cambia de dónde vienen los datos y a dónde van las órdenes.

**Nota de conteo:** la cifra exacta varía según módulo, modo de backtest y warm-up runtime del `IndicatorRegistry`. Auditoría reciente del catálogo usable para estrategias: **743 indicadores en General + OrderFlow**, más indicadores de **Depth** publicados dinámicamente en live/full; por eso la referencia documental correcta hoy es **~750+ indicadores** y no `~110+`.

---

## Stack Tecnológico

### Backend (Python 3.11+)
- **FastAPI** — Framework web async + WebSocket server
- **websockets** — Conexión a Binance (NO python-binance)
- **httpx** — Cliente REST async con retry backoff
- **aiosqlite** — SQLite async
- **pydantic-settings** — Configuración desde .env
- **pandas + pyarrow + numpy** — Backtesting y datos
- **pyyaml** — Estrategias de trading en YAML
- **anthropic>=0.40.0** — SDK de Anthropic para AI Analysis Engine
- **requests** — Usado en el CLI depth_recorder_cli.py y supervisor.py (llamadas síncronas al backend)

### Frontend (React 18)
- **Vite** — Build tool
- **TailwindCSS** — Estilos (tema dark trading)
- **Zustand** — Estado global
- **Native WebSocket API** — Conexión al backend

### Fuentes de Datos
- **WebSocket streams:** btcusdt@aggTrade, btcusdt@depth@100ms, btcusdt@markPrice@1s, btcusdt@forceOrder
- **REST polling:** Open Interest (60s), Top Trader Ratios (5min), OB Depth 5%/10% (30s)
- **Datos históricos:** Binance Data Vision (aggTrades bulk), REST (klines, OI histórico)

---

## Estado Actual del Proyecto

| Paso | Descripción | Estado |
|------|-------------|--------|
| Paso 1 | Conexión Binance + Motor de Datos | ✅ Completado |
| Paso 2 | Frontend React básico | ✅ Completado |
| Módulo 3.0 | Indicadores Generales | ✅ Completado |
| Módulo 3.1 | Indicadores Order Flow | ✅ Completado |
| Módulo 3.2 | Indicadores Profundidad | ✅ Completado |
| Paso 4 | Motor de Señales (Convergencia directa) | ✅ Completado |
| Paso 5 | Motor de Backtesting | ✅ Completado (modos fast/precise/full) |
| Módulo AI | AI Analysis Engine (claude-sonnet-4-6) | ✅ Completado |
| DepthRecorders | DepthRecorder 30s/SQLite + DepthHFRecorder 1s/Parquet | ✅ Completado |
| Supervisor | Script supervisor 24/7 (backend + HFRecorder + frontend) | ✅ Completado |
| LLM Generator | Generación autónoma de estrategias con LLMs — **pipeline v2**: arquetipos semánticos, catálogo filtrado (~743 runtime / ~1.238 semántico), validación R01-R08 + RA01, subprocess worker | ✅ Completado |
| Paso 6 | Análisis Sensibilidad y Robustez | Pendiente |
| Paso 7 | Crear y probar estrategias | Pendiente |
| Paso 8 | Motor de Ejecución (trading real) | Pendiente |
| Paso 9 | Paper Trading | Pendiente |
| Paso 10 | Producción con capital real | Pendiente |
| Paso 11 | Dashboard avanzado + multi-bot | Pendiente |

**Datos descargados:** 69 días de aggTrades (155M trades) via Binance Data Vision + OI histórico (26 días).

---

## Estructura de Archivos

```
RTB-Flow-v1.0/
├── .env
├── requirements.txt
├── CLAUDE.md                     # ← ESTE ARCHIVO
│
├── docs/                         # Documentación detallada por módulo
│   ├── DEPTH_AND_SUPERVISOR.md   # DepthRecorders + Supervisor 24/7
│   ├── SIGNAL_ENGINE.md          # Motor de Señales + Freshness + ExitManager
│   ├── AI_MODULE.md              # AI Analysis Engine completo
│   └── LLM_GENERATOR.md          # LLM Generator: loop autónomo, modelos, endpoints, CLI
│
├── backend/
│   ├── main.py                   # FastAPI app, lifespan, wiring de callbacks
│   ├── config.py                 # Settings + constantes
│   ├── binance/                  # Capa de datos (ws_manager, rest_client, stream_parser)
│   ├── engine/                   # Engines Paso 1 (aggregator, delta, vwap, dom, etc.)
│   ├── indicators/
│   │   ├── base.py               # BaseIndicatorModule, IndicatorRegistry, IndicatorValue
│   │   ├── general/              # MÓDULO 3.0 (volume_analyzer, trade_activity, bar_stats, vwap, volume_profile, ohlcv, oi, net_positions)
│   │   ├── orderflow/            # MÓDULO 3.1
│   │   └── depth/                # MÓDULO 3.2 (BookTracker es el CORE)
│   ├── recorder/                 # depth_recorder.py (30s/SQLite) + depth_hf_recorder.py (1s/Parquet)
│   ├── signals/                  # Motor de Señales (Paso 4)
│   │   ├── engine.py, exit_manager.py, models.py
│   │   ├── context_state.py, context_evaluator.py, trigger_evaluator.py
│   │   ├── market_mode.py, freshness.py
│   │   ├── strategy_loader.py, strategy_validator.py, signal_logger.py
│   │   └── strategies/           # YAMLs: momentum, absorption_fade, squeeze_breakout
│   ├── backtest/                 # config, data_downloader, data_loader, replay, simulator, metrics, report
│   ├── ai_analysis/              # collector, dom_processor, prompt_builder, claude_client, response_parser, module, routes
│   ├── generator/                # GeneratorEngine, GeneratorStorage, Combinator, Fitness, LLMRunConfig
│   │   └── llm_designer/         # StrategyIterator, DesignerConfig, PromptBuilder v2, ResponseParser, ContextManager, archetypes
│   ├── llm/                      # LLMProvider ABC, AnthropicProvider, OpenCodeZenProvider, factory, catalog
│   ├── api/                      # routes.py + ws_server.py + generator_routes.py
│   ├── storage/                  # database.py (SQLite)
│   └── utils/                    # logger.py, formatters.py
│
├── frontend/src/
│   ├── components/               # Tablas y paneles por módulo
│   ├── hooks/                    # useStore.js, useWebSocket.js, useAnalysis.js, useGenerator.js
│   ├── pages/                    # TradingPage, BacktestPage, AnalysisPage, GeneratorPage
│   └── styles/
│
├── data/
│   └── btcusdt/                  # aggTrades/, klines_1m/, oi_history/, depth_snapshots/
├── data/depth_history.db         # DepthRecorder 30s/SQLite
├── results/                      # Resultados de backtests
├── logs/                         # signals/, supervisor.log, backend.log, frontend.log
│
└── scripts/
    ├── download_history.py       # CLI descarga datos históricos
    ├── run_backtest.py           # CLI backtesting
    ├── depth_recorder_cli.py     # CLI control del DepthHFRecorder
    ├── llm_generator.py          # CLI stateless para runs LLM
    └── supervisor.py             # Supervisor 24/7
```

---

## Variables de Entorno (.env)

```
BINANCE_API_KEY=your_binance_api_key_here
BINANCE_API_SECRET=your_binance_api_secret_here
SYMBOL=BTCUSDT
USE_TESTNET=false
BACKEND_HOST=0.0.0.0
BACKEND_PORT=8000
ANTHROPIC_API_KEY=your_anthropic_api_key_here
```

## Constantes Clave (config.py)

```python
TIMEFRAMES = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}
DOM_GROUP_SIZE = 100              # Agrupación DOM cada $100
AGGRESSIVE_THRESHOLD_LARGE = 0.1  # BTC (whale)
AGGRESSIVE_THRESHOLD_MEDIUM = 0.01  # BTC (large)
OI_POLL_INTERVAL = 60             # segundos
MAX_AGGRESSIVE_ORDERS = 500
WS_RECONNECT_DELAY = 5
WS_MAX_RECONNECT_DELAY = 60
DEPTH_INDICATOR_THROTTLE_S = 0.5  # throttle de indicadores depth (500ms)

# Delta Acumulado — ventana de barras por timeframe (DELTA_ACCUM_BARS_BY_TF)
# Diseño basado en horizonte operativo real, no en número fijo de barras:
#   5m  → 96 barras ≈ 8h  (sesión completa Asia+Europa o Europa+NY)
#                           Scalping: contexto de sesión, no solo 2h de micro-flujo
#   15m → 64 barras ≈ 16h (día completo con estructura de 2 sesiones)
#                           Intradía: cubre apertura+desarrollo+cierre de una sesión diaria
#   1h  → 24 barras ≈ 1d  (día operativo completo)
#                           Intradía macro: sesgo sin volverse swing
#   4h  → 42 barras ≈ 7d  (semana completa de swings)
#                           Contexto: estructura semanal para IA y filtro de posiciones
#   1D  → 30 barras ≈ 1m  (mes completo — ciclo macro corto)
#                           Macro: ciclo mensual para AI Analysis Engine
DELTA_ACCUM_BARS_BY_TF = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}
DELTA_ACCUM_LABEL_BY_TF = {"5m": "8h", "15m": "16h", "1h": "1d", "4h": "7d", "1D": "1m"}

### Horizonte Unificado por Timeframe (REGLA DE DISEÑO)

**Principio:** El horizonte de contexto de un timeframe debe ser CONSISTENTE entre todos los indicadores acumulativos. Si el Delta dice "8h de contexto" y el CVD dice "4h de contexto", los indicadores no son comparables.

**Mapa de barras unificado** — usar SIEMPRE que un indicador acumule por timeframe:

| Timeframe | Barras | Horizonte | Rol |
|-----------|--------|-----------|-----|
| 5m | 96 | ≈ 8h | Scalping (sesión completa) |
| 15m | 64 | ≈ 16h | Intradía (día completo) |
| 1h | 24 | ≈ 1d | Intradía-L (día operativo) |
| 4h | 42 | ≈ 7d | Contexto (semana completa) |
| 1D | 30 | ≈ 1m | Macro (mes completo) |

**Indicadores que usan este mapa:**
- `DELTA_ACCUM_BARS_BY_TF` (backend/config.py) — Delta Calculator
- `CVD_HISTORY_BARS` (backend/indicators/orderflow/cvd.py) — CVD Calculator

**Regla:** Al crear un nuevo indicador acumulativo, REUTILIZAR este mapa. Solo desviarse si la lógica del indicador lo requiere explícitamente (documentar el porqué).

### Reset Selectivo por Timeframe

El CVD NO resetea todos los timeframes juros. Cada timeframe tiene su propio ciclo de acumulación:

| Reset | Frecuencia | Timeframes | Cuándo |
|-------|-----------|------------|--------|
| Diario | Cada medianoche UTC | 5m, 15m | 00:00 UTC todos los días |
| Semanal | Cada lunes | 1h | 00:00 UTC lunes |
| Trimestral | Cada 3 meses | 4h, 1D | 1 Ene, 1 Abr, 1 Jul, 1 Oct 00:00 UTC |
```

**Seed histórico al arrancar:** Al inicializar el backend, `OrderFlowModule.initialize()` llama a
`_seed_delta_from_klines()` que descarga klines históricas de la REST API de Binance y pre-carga
el historial del `DeltaCalculator` para cada TF. Usa `taker_buy_base_asset_volume` (índice 9 de
klines Binance) como proxy del volumen comprador y `total - taker_buy` como vendedor.
Esto permite que `delta_accum_24bars_{tf}` esté disponible desde el arranque sin esperar horas.

---

## Convenciones de Código

### Python (Backend)
- Todo async/await (asyncio)
- Typing hints en todas las funciones y métodos
- Docstrings breves en español
- Logging informativo pero no excesivo (NO loguear cada trade individual)
- Manejar gracefully: desconexiones, datos malformados, timeouts, división por cero
- Floats de Binance llegan como string → convertir a float
- Buffers con deque(maxlen=...) para limitar memoria
- Módulos importables y testeables de forma independiente

### React (Frontend)
- Componentes funcionales con hooks
- Selectores específicos del store: `const price = useStore(s => s.price)` (no suscribirse a todo)
- Throttle visual: no re-renderizar más de 4 veces/segundo
- Si WS desconectado, datos con opacity reducida (stale)

### Formato Numérico
- **Siempre formato europeo/latino:** punto para miles, coma para decimal
- Ejemplos: $95.432,50 | 1.234,5678 BTC | +0,45%

### Estética Frontend
- Tema dark trading (fondo #0a0e17, paneles #111827)
- Colores semánticos: verde `#22c55e` (compras/positivo), rojo `#ef4444` (ventas/negativo), azul `#3b82f6` (acento), púrpura `#a78bfa` (VWAP), amarillo `#f59e0b` (whale/alerta)
- Tipografía: JetBrains Mono (números), Inter (títulos)

#### Colores por Timeframe (OBLIGATORIO usar en todo el frontend)

| Timeframe | Rol | Color | Hex | Bg Badge |
|-----------|-----|-------|-----|----------|
| 5m | Scalping | 🟢 Esmeralda | `#34d399` | `#0a2a20` |
| 15m | Intradía | 🩵 Cyan/Teal | `#22d3ee` | `#0a2a30` |
| 1h | Intradía-L | 🔵 Azul | `#60a5fa` | `#1e3a5f` |
| 4h | Contexto/IA | 🟣 Púrpura | `#a78bfa` | `#2d1f4a` |
| 1D | Macro/IA | 🟠 Naranja | `#fb923c` | `#3a2015` |

→ Documentación completa: [`docs/FRONTEND_STYLE_GUIDE.md`](docs/FRONTEND_STYLE_GUIDE.md)

---

## Contratos de Diseño — Paso 7 (YAMLs)

### Estructura YAML v2.0 — Convergencia directa

Las estrategias usan `required_conditions` (AND) + `optional_conditions` (N de M):

```yaml
required_conditions:
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Delta acum 24 barras 4H positivo"

optional_conditions:
  min_required: 2
  conditions:
    - module: "general"
      indicator: "price_above_vwap_session"
      operator: "=="
      value: true
      description: "Precio sobre VWAP de sesión"

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

### exit_config — Configuración de salidas por estrategia
- `trailing: structure` recomendado para scalping (VPOC/VWAP como trailing SL)
- `tp1_close_pct: 50` (cerrar mitad en TP1, trailing protege el resto)
- `context_invalidation: true` siempre (red de seguridad macro)
- `max_hold_seconds: 1800` scalping, `7200` intradía
- `exit_on_exhaustion:` opcional (depende de si Módulo 3.2 está activo)

### Indicadores trapped con sufijo `_{tf}`
- `trapped_longs_active_4h`, `trapped_shorts_active_5m`, `trapped_longs_count_1h`, etc.
- En YAMLs usar `indicator: "trapped_longs_active"` con `timeframe: "4h"` → resuelve a `trapped_longs_active_4h`

### Volume Analysis — VolumeAnalyzer (`backend/indicators/general/volume_analyzer.py`)

Reemplaza la funcionalidad de volumen del antiguo BarStatsCalculator. Analiza el volumen por barra cerrada para cada timeframe usando estadísticas rolling (promedios, z-score, percentiles, ATR) y clasifica el estado del volumen en categorías interpretables. Recibe el volumen total de cada barra cerrada desde el aggregator/OHLCV y mantiene un historial circular (deque) por TF.

**Lookbacks por TF (ventana de referencia para cálculos estadísticos):**

| TF | Lookback | Horizonte | MIN_ENTRIES | Klines descargadas al arrancar |
|----|----------|-----------|-------------|-------------------------------|
| 5m | 864 barras | 3 días | 432 (1.5d) | 900 |
| 15m | 1440 barras | 15 días | 672 (7d) | 1500 |
| 1h | 360 barras | 15 días | 168 (7d) | 400 |
| 4h | 180 barras | 30 días | 84 (14d) | 200 |
| 1D | 90 barras | 90 días | 30 (30d) | 100 |

Cada TF tiene un horizonte diferente porque el contexto relevante cambia: para scalping (5m) importa lo que pasó en las últimas horas/días; para swing (4h) importa el último mes; para macro (1D) importa el último trimestre.

**Indicadores por TF (10 × 5 TFs = 50 indicadores):**
- `volume_{tf}` — volumen total de la última barra cerrada (BTC)
- `volume_{tf}_avg` — promedio rolling de la ventana de lookback
- `volume_{tf}_sma_short` — SMA(6): promedio de las últimas 6 barras (tendencia corta)
- `volume_{tf}_sma_long` — SMA(24): promedio de las últimas 24 barras (tendencia larga)
- `volume_{tf}_zscore` — cuántas desviaciones estándar se desvía el volumen actual del promedio
- `volume_{tf}_percentile` — rank del volumen actual en el historial (0-100), robusto contra outliers
- `volume_{tf}_atr` — Average True Range aplicado al volumen: mide cuánto cambia el volumen entre barras consecutivas (volatilidad del volumen)
- `volume_{tf}_unusual` — bool: True si z-score > 2.0 OR percentil ≥ 99. Detecta spikes puntuales
- `volume_{tf}_increasing` — tendencia de volumen basada en ratio SMA(6)/SMA(24): SURGE (>1.3) | RISING (>1.1) | NORMAL (>0.9) | DECLINING (>0.7) | DRY (≤0.7)
- `volume_{tf}_regime` — régimen actual basado en percentil: EXPLOSIVE (≥95) | HIGH (≥75) | NORMAL (≥25) | LOW (≥10) | DEAD (<10)
- `volume_{tf}_lookback` — label del periodo de referencia para frontend ("3d", "15d", "30d", "90d")

**Cómo interpretar:**
- **unusual=true** → spike puntual de volumen. Puede ser breakout, liquidación en cascada, o news event. Verificar con delta/CVD si es compra o venta.
- **increasing=SURGE** → las últimas 6 barras tienen volumen 30%+ mayor que las últimas 24. El volumen está en rampa → algo se está gestando (rally, breakout, squeeze).
- **increasing=DRY** → el volumen se está secando. En un rango, puede ser acumulación/distribución silenciosa → breakout inminente.
- **regime=EXPLOSIVE** → el volumen actual está en el top 5% del historial. Evento significativo en curso.
- **regime=DEAD** → mercado muerto, sin actividad. No operar.

### Trade Activity — TradeActivityAnalyzer (`backend/indicators/general/trade_activity.py`)

Analiza el número de trades por barra con lógicas estadísticas análogas a VolumeAnalyzer. Su indicador más valioso es la **divergencia volumen-trades** que diferencia actividad institucional (WHALE) de ruido retail (RETAIL). Usa los mismos lookbacks y horizontes que VolumeAnalyzer para consistencia.

**Indicadores por TF (9 × 5 TFs = 45 indicadores):**
- `trades_{tf}` — número de trades de la última barra cerrada
- `trades_{tf}_avg` — promedio rolling del lookback
- `trades_{tf}_zscore` — z-score del trade count vs promedio
- `trades_{tf}_percentile` — rank-based percentil (0-100)
- `trades_{tf}_unusual` — bool: spike puntual de trades (z > 2 OR p99)
- `trades_{tf}_increasing` — tendencia: SURGE | RISING | NORMAL | DECLINING | DRY
- `trades_{tf}_regime` — régimen: FRENZY (≥95) | ACTIVE (≥75) | NORMAL (≥25) | QUIET (≥10) | DEAD (<10)
- `trades_{tf}_vol_divergence` — divergencia volumen/trades: **WHALE** | **RETAIL** | NEUTRAL
- `trades_{tf}_lookback` — label del periodo de referencia ("3d", "15d", "30d", "90d")

**Divergencia volumen-trades (indicador clave para trading):**

| Condición | Señal | Significado | Acción |
|-----------|-------|-------------|--------|
| Vol percentil ≥ 75 AND Trades percentil < 50 | **WHALE** | Pocas órdenes de gran tamaño → institucional | Señal confiable, seguir la dirección |
| Trades percentil ≥ 75 AND Vol percentil < 50 | **RETAIL** | Muchas órdenes pequeñas → retail/pánico | Señal NO confiable, posible trampa |
| Otro | NEUTRAL | Correlación normal | Sin divergencia significativa |

**Cómo interpretar:**
- **WHALE** → pocas órdenes pero mueven mucho volumen. Institucionales entrando. Combinar con delta/CVD para confirmar dirección. Es la señal más valiosa de este indicador.
- **RETAIL** → miles de trades pero poco volumen total. Retail entrando en pánico (FOMO o capitulación). Frecuentemente marca reversiones → NO seguir ciegamente.
- **regime=FRENZY + vol_divergence=RETAIL** → máxima alerta de trampa retail. Muchos noobs entrando, pero sin respaldo de volumen institucional.
- **regime=QUIET + increasing=DRY** → mercado dormido. Operar solo en extremos de rango si hay contexto.

### Seed Histórico al Arrancar

Al inicializar el backend, `GeneralModule._seed_volume_trade_analyzers()` descarga klines históricas de la REST API de Binance y pre-carga los buffers de ambos analyzers. Esto permite que al arrancar (o reiniciar) el backend, las estadísticas estén disponibles inmediatamente sin esperar horas.

- Se excluye la última kline de cada descarga porque es la barra en formación (incompleta).
- Klines Binance: índice 5 = volume (base asset BTC), índice 8 = number of trades.
- El frontend muestra el periodo de lookback de forma discreta junto al TF (ej: "5m 3d", "1D 90d").

### OITracker — Open Interest (`backend/indicators/general/open_interest.py`)

Tracker de Open Interest (OI) que pollsea la REST API de Binance cada 60 segundos. Mantiene tres historias en memoria (corta 30min, larga 24h, semanal 7d) y produce indicadores de tendencia, cambios porcentuales, divergencias OI vs precio, y detección de liquidaciones masivas (flush).

**Indicadores que produce (13 indicadores):**
- `oi_current` — OI actual en BTC (dato global del contrato perpetuo, independiente del TF)
- `oi_trend_1h` — tendencia OI 1h vía regresión lineal: "rising"/"falling"/"flat" (slope_pct ±0.05%)
- `oi_trend_4h` — tendencia OI 4h vía regresión lineal: "rising"/"falling"/"flat"
- `oi_change_1h_pct` — cambio % en última hora (None si datos insuficientes)
- `oi_change_4h_pct` — cambio % en últimas 4 horas
- `oi_change_day_pct` — cambio % en últimas 24 horas
- `oi_high_24h` — máximo OI en 24h
- `oi_low_24h` — mínimo OI en 24h
- `oi_percentile_24h` — percentil actual dentro del rango 24h (0-100)
- `oi_percentile_week` — percentil actual dentro del rango 7 días (0-100, None si < 10 muestras)
- `oi_divergence` — dict con análisis de divergencia OI vs Precio: `{type, signal, oi_change_pct, price_change_pct}`
- `oi_flush` — dict con detección de liquidaciones masivas: `{detected, magnitude_pct, direction, window_minutes}`
- `timestamp` — timestamp del último poll en ms

**Seed histórico al arrancar**: Al iniciar, el OITracker descarga OI histórico de Binance REST:
- `_history_long` (24h): 48 muestras de 30min via `openInterestHist?period=30m&limit=336`
- `_history_week` (7d): 336 muestras de 30min (mismo request)
- `_history_short` (30min): 6 muestras de 5min via `openInterestHist?period=5m&limit=6`
Esto permite que al arrancar, indicadores como high/low 24h, cambios %, tendencias y percentiles estén disponibles inmediatamente.

**Divergencia OI vs Precio (señales de trading):**

| Condición | Señal | Interpretación |
|-----------|-------|----------------|
| OI↑ + Precio↓ | `SHORT_SQUEEZE_RISK` | Shorts entrando contra precio → squeeze inminente |
| OI↑ + Precio↑ | `TREND_CONFIRM` | Dinero nuevo confirmando tendencia alcista |
| OI↓ + Precio↑ | `SHORT_COVERING` | Short covering → movimiento NO sostenible |
| OI↓ + Precio↓ | `CAPITULATION` | Longs cerrando en pérdida → posible fondo |

**Flush / Wipeout (liquidaciones masivas):**
- Detecta caída de OI > 1.5% en ≤ 5 minutos → indica liquidaciones masivas
- `LONG_LIQUIDATION`: OI cae + precio cae (longs barridos)
- `SHORT_LIQUIDATION`: OI cae + precio sube (shorts barridos)

### NetPositionTracker — Top Trader Long/Short Ratio (`backend/indicators/general/net_positions.py`)

Tracker que pollea el Ratio L/S de Posiciones de Top Traders de Binance cada 5 minutos. Hace un seed histórico al inicio descargando 7 días de data, funcionando en memoria pura sin SQLite. 

Produce los siguientes indicadores para medir el comportamiento del "smart money" (Whales/Institucionales):
- `net_ls_ratio`: Ratio L/S actual de posiciones (ej: 1.25 = más longs)
- `net_long_pct` / `net_short_pct`: Porcentaje de dinero en long/short
- `net_trend_1h` / `net_trend_4h`: Regresión lineal de la tendencia ("rising"/"falling"/"flat")
- `net_percentile_7d`: Percentil del ratio L/S en los últimos 7 días
- `net_divergence`: Divergencia del ratio L/S vs Precio en ventana de 4H (`BULLISH_DIVERGENCE`, `BEARISH_DIVERGENCE`, `TREND_CONFIRM`, `NEUTRAL`)

### PriceLevelTracker — Breakout Detection System (`backend/indicators/general/price_levels.py`)

Tracker de máximos/mínimos por período con detección de **tap**, **breakout confirmado** y **false breakout**. Extensión mayor del antiguo sistema de niveles históricos.

#### Conceptos Nuevos

**Niveles del Período Anterior (`_prev_high`, `_prev_low`):**
Cuando un período se resetea (nuevo día, nueva semana, etc.), el high/low actual del período que termina se almacena como `_prev_high[period]` y `_prev_low[period]`. Estos se usan como referencia para detectar breakouts del período anterior.

**Tap Detection (`price_high_{period}_tap` / `price_low_{period}_tap`):**
- El precio toca el high/low del período anterior
- Tolerancia: 0.05% del nivel (ej: a $85.000 BTC ≈ $42.50)
- Cooldown: 300 segundos (5 min) por tap
- Booleano: True cuando está activamente dentro de la ventana de cooldown

**Breakout Detection (`price_high_{period}_breakout` / `price_low_{period}_breakout`):**
- State machine de 3 estados: NONE → PENDING → CONFIRMED
- HIGH breakout: precio excede `prev_high`, siguiente barra cierra encima
- LOW breakout: precio cae debajo de `prev_low`, siguiente barra cierra debajo
- Timeframe de confirmación varía por período

**False Breakout Detection (`price_high_{period}_breakout_false` / `price_low_{period}_breakout_false`):**
- Precio cruza el nivel pero el cierre de barra rechaza (wick arriba, cierra abajo)
- Confirmado cuando la siguiente barra también cierra del lado que rechaza
- Para HIGH false: wicks sobre `prev_high`, cierra debajo, siguiente barra también debajo
- Para LOW false: wicks bajo `prev_low`, cierra encima, siguiente barra también encima

#### Mapa de Timeframe de Confirmación

```
BREAKOUT_CONFIRM_TF = {
    "daily": "5m",
    "weekly": "5m",
    "monthly": "15m",
    "quarterly": "1h",
    "semiannual": "1h",
    "annual": "1h",
}
```

#### Indicadores que Produce (48 indicadores nuevos, ~72 totales)

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `price_prev_high_{period}` | float | High del período anterior (6 períodos) |
| `price_prev_low_{period}` | float | Low del período anterior (6 períodos) |
| `price_high_{period}_tap` | bool | Tap activo en previous high (6 períodos) |
| `price_low_{period}_tap` | bool | Tap activo en previous low (6 períodos) |
| `price_high_{period}_breakout` | bool | Breakout confirmado sobre previous high (6 períodos) |
| `price_low_{period}_breakout` | bool | Breakout confirmado bajo previous low (6 períodos) |
| `price_high_{period}_breakout_false` | bool | False breakout de previous high (6 períodos) |
| `price_low_{period}_breakout_false` | bool | False breakout de previous low (6 períodos) |

#### Ejemplo de Uso en YAML

```yaml
# Buscar longs cuando precio rompe máximo semanal anterior con confirmación 5m
context_filters:
  - indicator: "price_high_weekly_breakout"
    op: "=="
    value: true

# Evitar shorts cuando hay tap activo en low semanal (soporte cerca)
  - indicator: "price_low_weekly_tap"
    op: "=="
    value: false

# Filtro adicional: solo si no es false breakout
  - indicator: "price_high_weekly_breakout_false"
    op: "=="
    value: false
```

### BarStatsCalculator — DEPRECADO

Se mantiene activo **solo** para proveer `bar_stats_4h_history` usado por `MarketModeClassifier` (detección HH/HL y LH/LL). Sus indicadores de volumen/delta están 100% duplicados con OrderFlow (Módulo 3.1) y Volume Analysis. Será removido cuando MarketModeClassifier migre a OHLCV + Volume Analysis.

---

## Protocolo de Trading (Referencia para Motor de Señales)

El Motor de Señales implementa el **Sistema de Convergencia de Indicadores** de RTB-Flow v1.0:

### Sistema de Convergencia de Indicadores

El Motor de Señales evalúa estrategias usando convergencia directa de indicadores:

**Required Conditions (AND):** TODAS deben cumplirse para generar señal.
Son los indicadores core que definen la tesis del trade.
Ejemplo: Delta acum positivo + Absorción vendedora + DOM imbalance alcista.

**Optional Conditions (N de M):** Al menos N de las M opcionales deben cumplirse.
Son indicadores de soporte que añaden confianza.
Ejemplo: min_required=2 de [VWAP position, sat_on_bid, volume_spike].

**Convergence Score:** Total de condiciones cumplidas (required + optional).
Se usa para dimensionar la posición.

**Position Sizing — Basado en convergencia:**
- base_pct: tamaño base (ej: 1.0%)
- per_extra_optional: incremento por cada opcional extra cumplida sobre el mínimo (ej: +0.25%)
- max_pct: tope máximo (ej: 2.5%)
- Ejemplo: base=1.0%, min_required=2, 4 opcionales cumplidas → 1.0 + (4-2)*0.25 = 1.5%

**Market Mode** se mantiene como filtro macro (TRENDING_BULLISH, TRENDING_BEARISH, RANGE, TRANSITION).

### Modo de Mercado
- **Tendencial:** HH+HL o LH+LL en 4H → convergencia a favor de tendencia
- **Rango:** Precio entre VAH-VAL → Solo operar en extremos
- **Transición:** OI Squeeze o divergencia CVD → requiere mayor convergencia

---

## Comandos Útiles

```bash
# Supervisor 24/7 (backend + HFRecorder + frontend automático)
python scripts/supervisor.py start              # foreground (Ctrl+C para apagado limpio)
python scripts/supervisor.py start --daemon     # background (Windows)
python scripts/supervisor.py status             # estado: supervisor + backend + frontend + recorder
python scripts/supervisor.py log --lines 100    # últimas 100 líneas del log
python scripts/supervisor.py stop               # flush recorder + kill frontend + kill todo

# Backend manual (si no usas el supervisor)
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload

# Frontend manual
cd frontend && npm install && npm run dev

# Descargar datos históricos
python scripts/download_history.py --from 2025-01-01 --to 2025-03-01 --mode fast
python scripts/download_history.py --from 2025-01-01 --to 2025-03-01 --mode precise

# Backtest
python scripts/run_backtest.py --strategy momentum_long --from 2025-01-01 --to 2025-03-01 --mode precise
python scripts/run_backtest.py --strategy all --from 2025-01-01 --to 2025-03-01 --mode fast
python scripts/run_backtest.py --strategy momentum_long --from 2025-03-15 --to 2025-03-20 --mode full

# DepthHFRecorder
python scripts/depth_recorder_cli.py start
python scripts/depth_recorder_cli.py status
python scripts/depth_recorder_cli.py clean --before 2025-03-15
```

### IndicatorScheduler — Desacoplamiento de cómputo

El `IndicatorScheduler` (`backend/utils/indicator_scheduler.py`) desacopla la ingesta de datos de Binance del cálculo de indicadores:

- **Event loop**: solo acumula datos crudos (depth snapshots, trades, mark price) en buffers O(1)
- **Thread pool**: cada 2 segundos (configurable via `INDICATOR_SCHEDULER_INTERVAL_S`), un ciclo de cómputo procesa los buffers acumulados, calcula todos los indicadores (Módulos 3.0, 3.1, 3.2), evalúa el Signal Engine, y produce un snapshot listo para broadcast
- **Broadcast**: el event loop envía el snapshot pre-serializado a los clientes WS (fire-and-forget)

Ciclo típico: ~100-150ms. Esto deja ~1850ms de headroom por ciclo para futuras expansiones de indicadores.

Endpoint de métricas: `GET /api/scheduler/stats`
Constante de intervalo: `INDICATOR_SCHEDULER_INTERVAL_S` en `config.py`

---

## Limitaciones Conocidas

- Backtest modo `full` requiere datos previos del DepthHFRecorder (se acumula día a día)
- En modo fast/precise, el Módulo 3.2 no se activa (solo General + OrderFlow)
- En modo fast, indicadores Order Flow son aproximaciones (trades sintéticos desde klines)
- Binance puede desconectar WebSocket cada 24h → reconexión automática
- Open Interest REST tiene rate limit → no bajar de 60s
- Si el backend crashea mientras el HFRecorder graba, se pierde el buffer en memoria (máximo 1h de datos)
- Durante reconexión de WebSocket (5-60s), triggers que dependen del stream desconectado se deshabilitan automáticamente via FreshnessTracker

---

## Backtester Performance

### Intervalos de Evaluación

| Modo | `indicator_update_interval` | Razón |
|------|---------------------------|--------|
| `fast` | 60 segundos | Coincide con resolución de klines 1m. Paneo rápido de lógica. |
| `precise` | 5 segundos | Fidelity de scalping real con aggTrades. |
| `full` | 5 segundos | Máxima precisión con depth snapshots. |

### ContextEvaluator Caché Binario

El `ContextEvaluator` implementa un caché con el Protocolo de Trading BTC v2.5:

- **Primera evaluación:** calcula y cachea el `ContextState` completo
- **Evaluaciones siguientes:** retorna el caché inmediatamente si el timestamp no cruzó un boundary de vela 4H
- **Recálculo:** solo cuando se cierra una nueva vela 4H (~cada 4 horas)
- **Beneficio:** reduce drásticamente el tiempo de backtesting

### Logs en Backtest

| Escenario | Nivel | Detalle |
|----------|-------|----------|
| signal=HOLD en backtest | `DEBUG` | Silencioso para reducir I/O |
| signal=LONG/SHORT en backtest | `INFO` | Loguea entradas/salidas reales |
| Live mode | `INFO` | Sin cambios, todos los logs visibles |

---

## Documentación Detallada por Módulo

Antes de trabajar en un módulo específico, lee el archivo correspondiente en `docs/`:

| Archivo | Contenido | Cuándo leerlo |
|---------|-----------|---------------|
| `docs/FRONTEND_STYLE_GUIDE.md` | Paleta de colores por TF, colores semánticos, UI chrome, tipografía, reglas de uso | Cualquier trabajo en componentes UI |
| `docs/DEPTH_AND_SUPERVISOR.md` | DepthRecorders (30s + HF), Supervisor 24/7, CLI, endpoints, decisiones técnicas | Trabajo en recorders, supervisor, grabación de datos |
| `docs/SIGNAL_ENGINE.md` | Motor de señales, FreshnessTracker, ExitManager, flujo evaluate(), backtesting | Trabajo en estrategias, señales, backtesting, salidas |
| `docs/AI_MODULE.md` | AI Analysis Engine completo: arquitectura, endpoints, protocolo 5 pasos, decisiones | Trabajo en el módulo de análisis AI |
| `docs/LLM_GENERATOR.md` | LLM Generator v2: pipeline semántico con arquetipos, dos catálogos (~743 runtime / ~1.238 semántico), validación R01-R08 + RA01, subprocess worker, endpoints, CLI | Trabajo en generación LLM de estrategias |

---

## Frontend Visual — DOM y Órdenes Agresivas

### Layout del TradingPage

El dashboard utiliza un layout de **4 columnas**:

```
┌─────────────────┬──────────────────────┬──────────────────────┬─────────────────────────────┐
│ ÓRDENES         │ DOM + OB DEPTH       │ LIVE FOOTPRINT       │ INDICADORES                 │
│ AGRESIVAS       │ (stack vertical)     │ (columna dedicada)   │ (panel derecho scrollable)  │
│ (300px)         │ (380-440px aprox.)   │ (320-420px aprox.)   │ (flex: 1)                   │
└─────────────────┴──────────────────────┴──────────────────────┴─────────────────────────────┘
```

- **Columna 1:** Órdenes Agresivas con filtro de threshold
- **Columna 2:** DOM arriba + **OB DEPTH — LIQUIDEZ** abajo
- **Columna 3:** **LIVE FOOTPRINT** en columna propia
- **Columna 4:** resto de indicadores en columna scrollable

**Orden de paneles en columna 4 (de arriba a abajo):**
1. Volume Analysis + Trade Activity + Price Levels (3 columnas)
2. VWAP Multi + Volume Profile (lado a lado)
3. Open Interest | (Top Traders L/S arriba + RAW LIQUIDATIONS abajo)
4. **Delta Order Flow + Cumulative Volume Delta** (lado a lado, Delta más ancho)
5. **Imbalance + Absorción** (lado a lado)
6. Liquidations Enhanced
7. **Traders Atrapados + Sweeps** (lado a lado)
8. Depth Alerts
9. Depth Signals

**Nota responsive:** La grilla usa `width: '100%'` con `minWidth: '1800px'`. Si el viewport es menor a 1800px, el contenedor padre hace scroll horizontal. La columna 4 usa CSS Container Queries (`@container indicator-column`) para apilar filas automáticamente cuando el espacio real es insuficiente. No usar `width: max-content` en la grilla — causa expansión artificial e inconsistencias con los container queries.

**Paneles removidos del dashboard:** SignalPanel, StrategiesTable, SignalHistoryTable, P1AlertsPanel (funcionalidad de señales disponible vía backend, no en UI)

### DOM Table — Columnas y Funcionalidad

El DOM muestra **7 columnas** en este orden:

| Columna | Ancho | Descripción | Visual |
|---------|-------|-------------|--------|
| BIDS | 60px | Órdenes pasivas de compra | Barra azul proporcional a la cantidad |
| BUYS | 48px | Trades agresivos de compra | Fondo verde con intensidad |
| PRICE | 100px | Precio del nivel | Texto centrado |
| SELLS | 48px | Trades agresivos de venta | Fondo rojo con intensidad |
| ASKS | 60px | Órdenes pasivas de venta | Barra roja proporcional a la cantidad |
| DELTA | 55px | Buys - Sells | Color verde/rojo según signo |
| VOL | 75px | Volumen total (buys + sells) | **Barra gris proporcional al volumen** |

**Funcionalidades:**
- **Agrupación de precios:** Selector en el header ($10, $25, $50, $100, $250, $500, $1K)
- **Barras visuales:** BIDS, ASKS y VOL tienen barras de fondo que indican el tamaño relativo
- **Heatmap:** BUYS y SELLS tienen fondo colorido según la intensidad
- **Colores:** Verde = compra, Rojo = venta, Gris = volumen, Azul = bids

### Órdenes Agresivas

Tabla ubicada a la **izquierda del DOM** que muestra trades agresivos en tiempo real:

| Columna | Descripción |
|---------|-------------|
| HORA | Timestamp del trade |
| PRECIO | Precio de ejecución |
| BTC | Cantidad en BTC (≥0.1 resaltado en amarillo) |
| SIDE | BUY o SELL (coloreado) |
| TIPO | Categoría: WHALE, LARGE, MEDIUM |

**Filtro de Threshold:**
Botones en el header para filtrar por tamaño mínimo:
- `≥0.001` | `≥0.01` | `≥0.05` | `≥0.1` | `≥0.5` | `≥1.0` BTC

El footer muestra "Mostrando: X" (filtradas) vs "Total: Y" (todas).

### Backend — Footprint Data

El DOM Footprint acumula trades agresivos por nivel de precio:

```python
# backend/engine/dom.py
DOM_BASE_GROUP = 10  # Agrupación en buckets de $10
DOM_RANGE_USD = 10_000  # Rango ±$10k alrededor del precio actual

# Estructura de footprint enviada al frontend:
{
  "bids": [[precio, qty], ...],      # Órdenes pasivas compra
  "asks": [[precio, qty], ...],      # Órdenes pasivas venta
  "footprint": {                     # Trades agresivos por bucket
    "67930": [1.5, 0.8],             # [buys, sells] en BTC
    "67940": [0.3, 2.1],
    ...
  },
  "bid_total": 125.5,
  "ask_total": 98.3,
  "ratio": 1.28
}
```

---

### Cumulative Volume Delta (CVD) — Tabla Frontend

La tabla CVD muestra el flujo neto de volumen acumulado por timeframe, lado a lado con Delta Order Flow.

**Columnas:**

| Columna | Descripción |
|---------|-------------|
| TF | Timeframe con color por rol |
| CVD | Valor acumulado del CVD (positivo = comprador, negativo = vendedor) |
| Delta | Delta de la barra actual |
| Cambio | Cambio de CVD respecto a la barra anterior |
| Dirección | Tendencia: ↑ RISING / ↓ FALLING / → FLAT (compara últimas 3 barras) |
| Divergencia | Señal: ALCISTA ↑ / BAJISTA ↓ (con fuerza: fuerte/débil) |

**Badges de divergencia:**
- `ALCISTA ↑↑` — divergencia fuerte (≤2 barras de antigüedad)
- `ALCISTA ↑` — divergencia débil (>2 barras)
- `BAJISTA ↓↓` — divergencia fuerte
- `BAJISTA ↓` — divergencia débil

**Sub-fila:** Cuando hay divergencia activa, muestra la fuerza y antigüedad en barras.

---

### Live Footprint — Agrupación visual por timeframe

El backend del footprint live mantiene bins base de **$10** para todos los timeframes, pero el frontend reagrupa la visualización para reducir ruido en horizontes más altos.

**Agrupación visual actual en frontend:**

| TF | Grupo visual |
|----|--------------|
| 1h | $10 |
| 4h | $100 |
| 1D | $250 |

**Regla importante:** esta agrupación es **solo visual**. No cambia la lógica interna del backend ni el cálculo base del footprint. Para evitar inconsistencias, el frontend recalcula sobre la vista agrupada:
- `VPOC` visible
- `Delta VPOC` visible
- `levels` visibles
- porcentajes de participación por nivel

Esto permite que 4H y 1D sean más legibles sin introducir mezcla entre timeframes.

---

## Próximos Pasos

- **Paso 6:** Monte Carlo, Walk-Forward, Grid de sensibilidad, Stress testing
- **Paso 7:** Diseñar 5-10 estrategias Order Flow, validar con backtest + robustez
- **Paso 8:** Motor de ejecución real (Binance API orders, risk manager, kill switch)
- **Paso 9:** Paper trading 2-4 semanas
- **Paso 10:** Producción con capital real ($500 inicial)
- **Paso 11:** Dashboard avanzado (TradingView charts), múltiples pares, Telegram alerts

---

## Engram — Memoria Persistente

Engram es nuestra memoria persistente que sobrevive entre sesiones y compacciones. Se activa automáticamente cuando su lógica determina que hay información importante que guardar (decisiones de arquitectura, bugs no obvios, descubrimientos técnicos, preferencias del usuario). No es un log de cada cambio — es memoria de lo que importa.
