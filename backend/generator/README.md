# Strategy Generator — RTB-Flow v1.0 (Paso 7)

## Arquitectura del Pipeline

```
GeneratorConfig (frontend/API)
        │
        ▼
StrategyCombinator          ← genera YAMLs desde restricciones
  (combinator.py)             32 indicadores en catálogo (orderflow + depth + general)
        │
        ▼ lista de strategy dicts
GeneratorEngine             ← orquesta el loop async
  (engine.py)
        │
        ├──→ BacktestReplay  ← backtestea cada estrategia (precise | full)
        │     (modo fast requiere klines_1m — NO disponible actualmente)
        │
        ├──→ FitnessEvaluator ← calcula score + aplica filtros eliminatorios
        │     (fitness.py)
        │
        ├──→ WebSocket progress ← notifica al frontend en tiempo real
        │     (send_generator_progress)
        │
        └──→ GeneratorStorage ← persiste en SQLite (generator.db)
              (storage.py)      tablas: generator_runs, generator_strategies
```

## Uso via API

```bash
# Catálogo de indicadores disponibles
curl http://localhost:8000/api/generator/catalog

# Estado actual del generador
curl http://localhost:8000/api/generator/status

# Iniciar generación automática (RECOMENDADO: backtest_mode "precise")
curl -X POST http://localhost:8000/api/generator/run \
  -H "Content-Type: application/json" \
  -d '{
    "mode": "auto",
    "combinator": {
      "modules": ["orderflow"],
      "num_indicators": [2, 3],
      "direction": "LONG",
      "timeframes": ["5m"],
      "max_strategies": 10,
      "backtest_mode": "precise"
    },
    "date_from": "2026-01-05",
    "date_to": "2026-03-05",
    "initial_capital": 500,
    "leverage": 5,
    "min_profit_factor": 1.0,
    "min_trades": 30,
    "min_win_rate": 40.0,
    "max_drawdown_pct": 15.0,
    "max_stagnation_pct": 30.0,
    "max_consecutive_losses": 15
  }'

# Parar generación en curso
curl -X POST http://localhost:8000/api/generator/stop

# Listar últimos runs
curl http://localhost:8000/api/generator/runs

# Ver estrategias de un run
curl http://localhost:8000/api/generator/runs/{run_id}/strategies

# Detalle completo de una estrategia (equity curve + YAML + fitness_json)
curl http://localhost:8000/api/generator/strategies/{strategy_id}

# Descargar YAML de una estrategia
curl http://localhost:8000/api/generator/strategies/{strategy_id}/yaml

# Guardar estrategia en producción (copia YAML a backend/signals/strategies/)
curl -X POST http://localhost:8000/api/generator/strategies/{strategy_id}/save

# Eliminar un run y sus estrategias
curl -X DELETE http://localhost:8000/api/generator/runs/{run_id}

# Backtestear un YAML manualmente (sin filtros eliminatorios)
curl -X POST http://localhost:8000/api/generator/run-manual \
  -H "Content-Type: application/json" \
  -d '{"yaml_content": "name: mi_estrategia\n...", "date_from": "2026-01-05", "date_to": "2026-03-05", "initial_capital": 500, "leverage": 5}'
```

## Uso via Frontend

URL: `http://localhost:5173/generator`

**Tab Auto:** Configura módulos, dirección, timeframes, SL/TP, max estrategias → "Generate & Backtest"

**Tab Manual:** Pega un YAML propio → "Backtest Manual" → evalúa fitness sin filtros

**ProgressPanel:** Se actualiza en tiempo real via WebSocket (tipo `generator_progress`)

**ResultsTable:** Tabla sorteable con todas las métricas → "Ver" abre DetailPanel con equity curve + exit reasons + YAML

**RunHistory:** Historial de runs → click para recargar resultados

## Modos de Backtest

| Modo | Fuente de datos | Estado | Recomendado para |
|------|----------------|--------|-----------------|
| `precise` | aggTrades (tick-by-tick) | ✅ Disponible | Validación real, scalping |
| `full` | aggTrades + DepthHF Parquet | ⚠️ Requiere DepthHFRecorder activo | Estrategias con señales de profundidad |
| `fast` | klines_1m | ❌ klines_1m no descargados | — |

**IMPORTANTE:** Siempre usar `precise` como modo por defecto. `fast` no está disponible actualmente (requiere descargar klines_1m via `scripts/download_history.py`).

## Catálogo de Indicadores

El catálogo del generador incluye indicadores de los módulos orderflow, depth y general. El generador construye estrategias con:
- **Required conditions:** Indicadores core que definen la tesis (2-3 por estrategia)
- **Optional conditions:** Indicadores de soporte con min_required (3-5 por estrategia, min_required=2 típicamente)

Indicadores disponibles (ver IndicatorRegistry para lista completa):
- **orderflow:** delta_current, cvd_direction, absorption_buy_cluster, absorption_sell_cluster, imbalance_ratio, aggressive_buy_volume, aggressive_sell_volume, liquidations_long, liquidations_short, trapped_longs_active, trapped_shorts_active, oi_longs_entering, oi_shorts_entering, sweep_detected, sweep_direction
- **depth:** bid_wall_strength, ask_wall_strength, pulling_bids, pulling_asks, stacking_bids, stacking_asks, spoofing_detected, layering_detected, ltht_buy, ltht_sell, heatmap_bid_support, heatmap_ask_resistance, exhaustion_buy, exhaustion_sell, sat_on_bid, sat_on_offer, dom_imbalance_pct
- **general:** price_above_vwap_session, vwap_distance_pct, oi_change_pct, volume_ratio

## Fitness Score

**Fórmula:** `fitness = 0.30×(ret_dd/10) + 0.25×(pf/5) + 0.25×(1-stag/100) + 0.20×(1-|dd|/50)`

| Score | Interpretación |
|-------|---------------|
| > 0.8 | Excelente |
| > 0.6 | Bueno |
| > 0.4 | Aceptable |
| < 0.4 | Descartable |

**Métricas adicionales** (calculadas por FitnessEvaluator, no en BacktestMetrics):
- `ret_dd_ratio` = net_profit / max_drawdown_abs
- `stagnation_pct` = % de puntos equity sin nuevo high (0=perfecto, 100=no crece)
- `stability` = R² regresión lineal equity curve (1=crecimiento perfectamente lineal)

## Filtros Eliminatorios (defaults)

| Filtro | Default | Descripción |
|--------|---------|-------------|
| `min_profit_factor` | 1.0 | PF mínimo |
| `max_drawdown_pct` | 15.0 | DD máximo (%) |
| `min_trades` | 30 | Mínimo de trades |
| `min_win_rate` | 40.0 | Win rate mínimo (%) |
| `max_consecutive_losses` | 15 | Máx pérdidas consecutivas |
| `min_avg_trade_pnl` | 0.0 | Avg trade mínimo (USDT) |
| `max_stagnation_pct` | 30.0 | Estancamiento máximo (%) |
| `min_payout_ratio` | 0.0 | Sin filtro por defecto |

## Base de Datos

SQLite: `data/generator.db`

```
generator_runs        → metadata de cada run (status, totales, elapsed)
generator_strategies  → todas las estrategias evaluadas (métricas + YAML + equity_curve_json + fitness_json)
```
