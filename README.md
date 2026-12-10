# RTB-Flow v1.0

Sistema de trading algorítmico para **BTCUSDT Perpetual Futures (Binance)** basado en **Order Flow**, **DOM / Level 2**, indicadores multi-timeframe y un motor de señales por **convergencia directa**.

> Prioridad del proyecto: investigar y validar bots de scalping e intradía. El repositorio contiene carriles de ejecución construidos y gateados, pero **no demuestra rentabilidad ni salud operativa actual**. El dashboard es una herramienta de monitoreo y debug, no el producto final.

## Qué es RTB-Flow

RTB-Flow (RamTraderBook Flow) combina:

- **Datos tick-by-tick** (`aggTrade`)
- **Depth / DOM live** (`depth@100ms`)
- **Open Interest**
- **Top Traders Long/Short Ratio**
- **Volume Profile / VWAP / Price Levels**
- **Indicadores Order Flow y Profundidad**
- **Backtesting multi-modo**
- **AI Analysis Engine** separado de la operativa

La arquitectura está diseñada para que los módulos de indicadores y el motor de señales sean **agnósticos al origen de datos**: el mismo core funciona en **live** y en **backtest**.

---

## Principios clave

- **Scalping e intradía primero**
- **El AI Analysis Engine NO participa en la ejecución**
- **El dashboard NO toma decisiones de trading**
- **Los indicadores se reutilizan entre live y replay**
- **El backtester valida primero ventanas cortas con alta fidelidad**

---

## Arquitectura

Un repositorio, tres programas: **Data** (API 8000, UI 5174) captura y
visualiza mercado; **Lab** (API 8001, UI 5173) reúne investigación, Generator,
AI y backtesting; los **bots** corren independientemente con
`scripts/trading_supervisor.py`. Estos puertos corresponden al modo split.
Operación y rollback: [`docs/OPERATIONS_RUNBOOK.md`](docs/OPERATIONS_RUNBOOK.md).

```text
BINANCE (WebSocket + REST)
    │
    ▼
CAPA DE DATOS (backend/binance/)
    │
    ├──→ MÓDULO 3.0 — General
    │      VWAP, VPOC, VAH/VAL, OI, Net L/S,
    │      Volume Analysis, Trade Activity, Price Levels
    │
    ├──→ MÓDULO 3.1 — Order Flow
    │      Delta, CVD, Absorción, Imbalance,
    │      Liquidations, Trapped Traders, Sweeps, Footprint
    │
    ├──→ MÓDULO 3.2 — Profundidad
    │      DOM, Pulling, Stacking, Walls,
    │      Spoofing, Layering, OB Depth
    │
    ├──→ DepthRecorder 30s / SQLite
    └──→ DepthHFRecorder 1s / Parquet
    │
    ▼
INDICATOR REGISTRY (~750+ indicadores)
    │
    ▼
MOTOR DE SEÑALES
    │
    ├──→ BACKTESTER NAUTILUS (Cribado | Replay compat | Replay Nautilus)
    └──→ EJECUCIÓN PAPER / TESTNET / MAINNET (carriles construidos y gateados)
```

El motor legacy y sus modos `fast`/`precise`/`full` están retirados; ver
[`docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md`](docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md).

---

> Nota: la cifra exacta es dinámica porque el registry expone indicadores según módulo, modo y warm-up runtime. Auditoría reciente del catálogo usable para estrategias: **743 indicadores en General + OrderFlow**, más indicadores de **Depth** publicados dinámicamente en live/full; por eso la documentación usa **~750+** como orden de magnitud actual.

## Estado actual

| Componente | Estado de implementación (no salud live) |
|---|---|
| Conexión Binance + motor de datos | ✅ Construida; conectividad actual no verificada |
| Frontend React | ✅ Construido; disponibilidad supervisada no afirmada |
| Módulo 3.0 — General | ✅ |
| Módulo 3.1 — Order Flow | ✅ |
| Módulo 3.2 — Profundidad | 🟡 Parcial: DOM/Walls/Stacking/Exhaustion + Layering, solo SCREENING |
| Motor de Señales | ✅ |
| Backtester | ✅ |
| AI Analysis Engine | ✅ |
| DepthRecorders | ✅ |
| Supervisor 24/7 | ✅ Construido; estado del proceso no verificado por este documento |
| Robustez / sensibilidad | ✅ Infraestructura construida; no prueba edge |
| Estrategias YAML | 🟡 Pipeline construido; sin estrategia validada para promoción |
| Paper trading | ✅ Carril construido; milestone de estrategia pendiente |
| Testnet | ✅ Carril construido; evidencia sostenida pendiente |
| Motor de ejecución mainnet | ✅ Construido y hard-gated OFF |
| Producción con capital real | ⛔ No validada ni armada |

Los estados anteriores describen **capacidad implementada**, no un chequeo live. Para el estado detallado y los gates de promoción, ver [`docs/NAUTILUS_STATUS.md`](docs/NAUTILUS_STATUS.md).

---

## Stack tecnológico

### Backend
- Python 3.11+
- FastAPI
- websockets
- httpx
- aiosqlite
- pandas / pyarrow / numpy
- pydantic-settings
- PyYAML

### Frontend
- React 18
- Vite
- TailwindCSS
- Zustand
- WebSocket API nativa

### Datos
- Binance WebSocket: `aggTrade`, `depth@100ms`, `markPrice@1s`, `forceOrder`
- Binance REST: Open Interest, Top Trader Ratios, históricos

---

## Estructura del repositorio

```text
backend/
  api/                # rutas HTTP + WS
  backtest/           # RETIRADO el motor: solo quedan data_loader, data_downloader, indicator_availability, retirement + coverage congelado
  binance/            # ws manager, parser, rest client
  engine/             # aggregator, dom, delta, etc.
  indicators/         # general / orderflow / depth
  recorder/           # depth recorders
  signals/            # signal engine y estrategias
  ai_analysis/        # módulo AI separado de trading

frontend/src/
  components/         # paneles y tablas
  hooks/              # store + websocket + analysis
  pages/              # TradingPage, BacktestPage, AnalysisPage

scripts/
  supervisor.py
  run_backtest.py
  download_history.py
  depth_recorder_cli.py

docs/
  AI_MODULE.md
  DEPTH_AND_SUPERVISOR.md
  SIGNAL_ENGINE.md
  FRONTEND_STYLE_GUIDE.md
```

---

## Instalación

### 1) Clonar

```bash
git clone https://github.com/ramtraderbook/RTB-Flow-v1.0.git
cd RTB-Flow-v1.0
```

### 2) Backend

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### 3) Frontend

```bash
cd frontend
npm install
cd ..
```

### 4) Variables de entorno

Crear `.env` en la raíz:

```env
BINANCE_API_KEY=your_binance_api_key_here
BINANCE_API_SECRET=your_binance_api_secret_here
SYMBOL=BTCUSDT
USE_TESTNET=false
BACKEND_HOST=0.0.0.0
BACKEND_PORT=8000
ANTHROPIC_API_KEY=your_anthropic_api_key_here
```

---

## Ejecutar el proyecto

### Modo split: Data y Lab

Desde la raíz en Windows, iniciar Data y Lab con sus launchers (`scripts\start_data_split.cmd`
inicia automáticamente el nodo de indicadores Rust si aún no está corriendo; usar
`scripts\start_indicator_node.cmd` solo para reinicios o mantenimiento independiente
del nodo); la UI Lab queda al frente en otra consola:

```bat
scripts\start_data_split.cmd
scripts\start_lab.cmd
scripts\start_lab_ui.cmd
```

Los bots se gestionan independientemente con `scripts/trading_supervisor.py`.
Para estado, parada y retorno a all-in-one, consultar el
[`runbook operativo`](docs/OPERATIONS_RUNBOOK.md).

Otros comandos útiles del supervisor Data (un `start` sin `--split` limpia el
flag split guardado; no reinicia un backend ya activo):

```bash
python scripts/supervisor.py start --split --daemon
python scripts/supervisor.py status
python scripts/supervisor.py log --lines 100
python scripts/supervisor.py stop
```

### Backend manual (all-in-one)

```bash
python -m uvicorn backend.main:app --app-dir <ROOT_DIR_ABSOLUTE> --host 0.0.0.0 --port 8000 --no-proxy-headers --reload
```

`<ROOT_DIR_ABSOLUTE>` MUST be the absolute local path to this repo. The supervisor trust gate does not accept `--app-dir .`.

### Frontend manual (all-in-one)

```bash
cd frontend
npm run dev
```

---

## Backtesting

El backtester legacy (`scripts/run_backtest.py`, modos `fast`/`precise`/`full`) está **RETIRADO**: no queda ejecución que invocar y los módulos del engine fueron borrados del repo.

- `POST /api/backtest/run` y `POST /api/backtest/cancel` responden **HTTP 410** con el payload `legacy_backtest_retired`.
- `scripts/run_backtest.py` y `llm_generator.py submit` salen con **código 2** (mismo JSON en stderr, antes de tocar DB o engine). `--help` y `--info` siguen funcionando; `--build-cache`/`--build-cache-dir` ya no existen.
- El historial (`GET /api/backtest/runs`) y la disponibilidad de datos (`GET /api/backtest/data-availability`) siguen disponibles; `GET /api/backtest/status` mantiene su forma `{"status":"idle"}`.

El único camino de backtest es el **motor Nautilus (canónico)**:

```bash
# Replay Nautilus (fiel a paper/real) — default, sin flags de cache
python scripts/run_backtest_nautilus.py --strategy momentum_long --from 2026-03-01 --to 2026-03-31
# Cribado (cache, rápido, SOLO señales — NUNCA confiar PnL/WR)
python scripts/run_backtest_nautilus.py --strategy momentum_long --from 2026-03-01 --to 2026-03-31 --use-nautilus-cache
```

Referencia completa: `docs/NAUTILUS_BACKTESTER_USAGE.md`.

---

## Descarga de históricos

```bash
python scripts/download_history.py --from 2025-01-01 --to 2025-03-01 --mode fast
python scripts/download_history.py --from 2025-01-01 --to 2025-03-01 --mode precise
```

---

## Recorders de profundidad

```bash
python scripts/depth_recorder_cli.py start
python scripts/depth_recorder_cli.py status
python scripts/depth_recorder_cli.py clean --before 2025-03-15
```

---

## Documentación recomendada

- `docs/OPERATIONS_RUNBOOK.md`
- `docs/SIGNAL_ENGINE.md`
- `docs/DEPTH_AND_SUPERVISOR.md`
- `docs/AI_MODULE.md`
- `docs/FRONTEND_STYLE_GUIDE.md`
- `CLAUDE.md` — contexto operativo y reglas del proyecto

---

## Restricciones y notas importantes

- El **AI Analysis Engine** es solo lectura y no alimenta al motor de señales.
- El backtester legacy está retirado (HTTP 410 / CLI exit 2); todo backtest va por el motor Nautilus (`scripts/run_backtest_nautilus.py`).
- Binance puede cortar el WebSocket periódicamente; el sistema contempla reconexión.
- Open Interest tiene rate limits; no bajar el polling por debajo de 60s.

---

## Roadmap

1. Robustez y sensibilidad
2. Estrategias YAML de scalping / intradía
3. Motor de ejecución real
4. Paper trading
5. Producción con capital real
6. Dashboard avanzado y multi-bot

---

## Autor

**Ramiro / RamTraderBook**

- X: https://x.com/ramTraderBook
- Telegram: `@Ramtraderbook`
- Web: https://ramtraderbook.com/
