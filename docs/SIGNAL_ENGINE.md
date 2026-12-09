# Motor de Señales — Referencia Técnica de Implementación

> El SignalEngine legacy ya no corre en Data; sus endpoints responden HTTP 410 (`legacy_signal_engine_retired`). Las estrategias se evalúan en bots y backtest Nautilus. El contenido legacy siguiente es referencia histórica.

> **⚠️ Carril LEGACY (en retiro).** Este doc cubre el motor de señales del carril
> **Legacy** (`backend/signals/`, modos `fast`/`precise`/`full`). El motor **canónico**
> es **Nautilus** (`backend_nautilus/signals/`), con su propio `FreshnessTracker`/
> `ExitManager` y la ejecución vía `SimulatedExchange`. Todo desarrollo nuevo va al carril
> Nautilus. Para el estado real y la operación del backtester canónico, ver
> `docs/NAUTILUS_STATUS.md` y `docs/NAUTILUS_BACKTESTER_USAGE.md`.
>
> Referencia para desarrolladores que trabajan en el código del motor.
> Para diseñar estrategias YAML, ver `manual/ENTRY_DESIGN.md`.
> Para la visión general del sistema, ver `CLAUDE.md`.

---

## Arquitectura del Motor de Señales

### Componentes y sus archivos

| Componente | Archivo | Responsabilidad |
|------------|---------|-----------------|
| `SignalEngine` | `backend/signals/engine.py` | Orquestador principal. Ciclo evaluate() cada 5s. |
| `ContextEvaluator` | `backend/signals/context_evaluator.py` | Produce ContextState (Market Mode). Caché hasta cierre 4H. |
| `MarketModeClassifier` | `backend/signals/market_mode.py` | Clasifica TRENDING_BULLISH / TRENDING_BEARISH / RANGE / TRANSITION. |
| `TriggerEvaluator` | `backend/signals/trigger_evaluator.py` | Evalúa required_conditions (AND) + optional_conditions (N de M). |
| `ExitManager` | `backend/signals/exit_manager.py` | 7 mecanismos de salida en prioridad estricta. |
| `FreshnessTracker` | `backend/signals/freshness.py` | Monitorea edad de los datos por source. Modo HOLD si críticos stale. |
| `SignalLogger` | `backend/signals/signal_logger.py` | Persiste señales en `logs/signals/`. |
| `strategy_loader` | `backend/signals/strategy_loader.py` | Parsea YAML → objetos Strategy, StopLossConfig, ExitConfig, etc. |
| `strategy_validator` | `backend/signals/strategy_validator.py` | Valida que los indicadores del YAML existen en el registry. |
| Modelos | `backend/signals/models.py` | Dataclasses: Signal, Strategy, EvaluationResult, ExitConfig, etc. |

### Flujo de evaluate()

```
evaluate() cada 5s
    │
    ├── [1] ¿Contexto válido? → Si no: _update_context() → ContextState
    │
    ├── [2] ¿Posición abierta?
    │       ├── ExitManager.check_exit() → 7 mecanismos en prioridad
    │       │   ├── SL hit → cerrar 100%
    │       │   ├── TP1 hit → cerrar tp1_close_pct% (partial), mantener posición
    │       │   ├── TP2 hit → cerrar restante (solo si tp1_hit==True)
    │       │   ├── Trailing → actualizar SL, verificar hit
    │       │   ├── Contexto invalidado → cerrar 100%
    │       │   ├── Max hold time → cerrar 100%
    │       │   └── Tape exhaustion → cerrar 100% (solo en profit)
    │       └── Si ExitManager no cerró → _check_exit_conditions() YAML
    │
    └── [3] Sin posición → evaluar triggers por estrategia
            Para cada Strategy:
              - cooldown check
              - daily limit check
              - TriggerEvaluator.evaluate_strategy()
              - Si LONG/SHORT → OpenPosition.from_signal() + callbacks

Cierre vela 4H → on_period_close("4h") → fuerza _update_context()
```

---

## Signal Freshness (FreshnessTracker)

**Archivo:** `backend/signals/freshness.py`

### Thresholds de frescura

| Source | Tipo | max_age | Impacto si stale |
|--------|------|---------|-----------------|
| `aggTrade` | **crítico** | 10s | HOLD total — no abrir posiciones |
| `depth` | **crítico** | 15s | HOLD total — no abrir posiciones (`DEPTH_FRESHNESS_MAX_AGE = 15.0`, tolera cortes/reconnects breves) |
| `markPrice` | no crítico | 10s | Condiciones afectadas se omiten |
| `open_interest` | no crítico | 180s | Condiciones afectadas se omiten |
| `top_traders` | no crítico | 900s | Condiciones afectadas se omiten |
| `ob_depth` | no crítico | 90s | Condiciones afectadas se omiten (OB Depth REST, poll cada 30s) |
| `bar_close_5m` | no crítico | 330s | Condiciones afectadas se omiten |
| `bar_close_15m` | no crítico | 930s | Condiciones afectadas se omiten |
| `bar_close_1h` | no crítico | 3630s | Condiciones afectadas se omiten |
| `bar_close_4h` | no crítico | 14700s | Condiciones afectadas se omiten |

### Comportamiento detallado con datos stale

- **Critical stale (aggTrade o depth):** TriggerEvaluator retorna HOLD antes de evaluar condiciones. ExitManager: solo `context_invalidation` ejecuta; SL/TP siguen activos con precio congelado; trailing y tape exhaustion deshabilitados.
- **Non-critical stale:** la condición afectada se omite de `active_conds`. Si quedan menos opcionales cumplidas que `min_required` → HOLD natural.
- **Backtest:** todos los checks son no-ops. `freshness_tracker=None` en TriggerEvaluator y ExitManager. Guard `_backtest_mode=True` en engine.py.

### Wiring en main.py

```python
touch_source("aggTrade")          # en _on_trade()
touch_source("depth")             # en _on_depth()
touch_source("markPrice")         # en _on_mark_price()
touch_source("bar_close_{tf}")    # en _on_period_close()
touch_source("open_interest")     # en _oi_update_callback()
```

### Endpoints de health

- `GET /api/freshness/health` — reporte OK/stale por source
- `GET /api/signals/health` — formato frontend: `{timestamp_ms, all_healthy, critical_stale, sources}`

### WebSocket: data_health_alert

Emitido via `check_transitions()` en cada `evaluate()` **solo cuando cambia** el estado de un source (fresh→stale o stale→fresh). No hay spam en cada tick.

---

## Sistema de Salidas (ExitManager)

**Archivo:** `backend/signals/exit_manager.py`

### Detalles de implementación

- `OpenPosition` reemplaza los primitivos `position_open` / `position_strategy` de engine.py. Contiene: `entry_price`, `current_sl`, `tp1_hit`, `remaining_pct`, `trailing_activated`, `highest_price`, `lowest_price`.
- `ExitSignal` es interno — describe la decisión de salida. Diferente de `Signal` (que describe apertura).
- Trailing structure: lee `footprint_vpoc_5m`, `footprint_vpoc_15m`, `vwap_session` del registry. Fallback a `trailing_percentage` si no hay candidatos válidos. **Invariante: `current_sl` NUNCA retrocede** (assertion en código).
- Trailing swing: campo `trailing_use_swing: true` en ExitConfig pero **no implementado** — `bar_stats_5m_history` no existe en el registry. Solo VPOC/VWAP (Opción A) disponibles.
- `exit_conditions` del YAML se evalúan en `engine._check_exit_conditions()` como complemento al ExitManager. La primera que dispara cierra todo.

### Cadena de prioridad con freshness

```
aggTrade stale?
  → Solo context_invalidation disponible (los demás necesitan precio fresco)

depth stale?
  → SL, TP1, TP2, context_invalidation, max_hold_time: activos
  → Trailing y tape exhaustion: deshabilitados (dependen de datos de profundidad)
```

---

## ContextEvaluator y MarketModeClassifier

**Archivos:** `backend/signals/context_evaluator.py`, `backend/signals/market_mode.py`

### Protocolo de caché

```python
# Boundaries Binance 4H (UTC): 00:00, 04:00, 08:00, 12:00, 16:00, 20:00
current_4h_boundary_ms = (int(now_s) // 14400) * 14400 * 1000

if cached_state is None or current_4h_boundary_ms > cached_4h_boundary_ms:
    # Recalcular — nuevo período 4H
else:
    # Retornar caché — mismo período 4H (O(1))
```

**Beneficio en backtest:** evita recalcular Market Mode en cada tick. En un backtest de 3 meses con `indicator_update_interval=5s`, esto elimina millones de clasificaciones innecesarias.

### Inputs del MarketModeClassifier

```python
bar_stats_4h_history   # detectar HH/HL y LH/LL (últimas 6 barras, usa las 3 más recientes)
vwap_session           # VWAP de sesión
vah_4h / val_4h        # extremos del Volume Profile 4H
ohlcv_4h_close         # precio actual
oi_squeeze_4h          # squeeze de Open Interest
cvd_divergence_4h      # divergencia CVD vs Precio
```

### Prioridad de clasificación

```
TRANSITION      → oi_squeeze_4h == True  OR  cvd_divergence_4h in ("BULLISH", "BEARISH")
TRENDING_BULLISH → HH+HL en 3 barras 4H  AND  ≥2 cierres sobre VWAP
TRENDING_BEARISH → LH+LL en 3 barras 4H  AND  ≥2 cierres bajo VWAP
RANGE            → precio dentro de VAH/VAL
fallback         → mantiene el modo anterior
```

---

## Backtesting

**Archivos:** `backend/backtest/`

- Instancias FRESCAS de indicadores y motor en cada run (no reutiliza las del live).
- `initialize_for_backtest()` disponible en General, OrderFlow y DepthModule — NO hace requests REST.
- CLI independiente: funciona sin levantar el servidor web.

### Modos

| Modo | Datos | Módulo 3.2 | `indicator_update_interval` |
|------|-------|-----------|---------------------------|
| `fast` | Klines 1m (~0,5 MB/día) | No | 300s |
| `precise` | aggTrades vectorizado (~300 MB/día) | No | 5s |
| `full` | aggTrades + depth snapshots 1s | Sí | 5s |

> **Nota:** en `fast` el replay fuerza `indicator_update_interval = 300` (`replay.py`: el TF mínimo del sistema es 5m, evaluar cada 60s solo repetiría trabajo sin cambiar señales). El default de config (60s) queda sobreescrito por el replay.

- Datos descargados via Binance Data Vision (bulk, sin rate limits).
- Modo `full` requiere datos del DepthHFRecorder en `data/btcusdt/depth_snapshots/`. Si no hay datos → error claro con rango disponible.

### Comportamiento de módulo ausente (Depth en fast/precise)

Si una condición del YAML referencia el módulo `depth` y ese módulo no existe en el registry:
- **En backtest:** condición = `True` (neutral — no bloquea la señal)
- **En live:** condición = `False` (seguro — no opera sin datos)

### Logs en backtest

- Señales HOLD → `DEBUG` (silenciosas, para reducir I/O)
- Señales LONG/SHORT → `INFO` (visibles para debugging)

---

## Indicadores

- Todos heredan de `BaseIndicatorModule` (`backend/indicators/base.py`) — interfaz estándar.
- Se registran en `IndicatorRegistry` — acceso uniforme via `registry.get(module, indicator_name)`.
- `process_trade()` en sub-calculadores es O(1) — cálculos pesados solo al cierre de período.
- El state del frontend es anidado: `indicators: { general: {}, orderflow: {}, depth: {} }`.
- Alertas P1 (absorción, squeeze, cascada, sweep) llegan como mensajes WS separados.

### Patrón: gate de toxicidad de flujo (VPIN, A-08)

Un gate de toxicidad (bloquear entradas cuando el flujo informado está HIGH/EXTREME) se
expresa como una `required_condition` plana — no requiere código nuevo en `TriggerEvaluator`.
Un valor `None` (warmup, `vpin_percentile`/`vpin_toxicity_active` aún sin sembrar) siempre
evalúa a `False` en un required condition → **fail-closed** durante el warmup, sin campo
`on_missing`. Ver `backend/signals/strategies/vpin_toxicity_gate_scalp_long.yaml`:

```yaml
required_conditions:
  - module: "orderflow"
    indicator: "vpin_toxicity_active"
    operator: "=="
    value: false
    description: "VPIN toxicity gate — bloquea si flujo informado HIGH/EXTREME (o warmup)"
```

---

## Conexión a Binance

- Usar `websockets` directamente, **NO** python-binance (control total sobre reconexión).
- Combined stream URL para 4 streams simultáneos.
- Reconexión automática con backoff exponencial (5s → 60s máx).
- REST con `httpx.AsyncClient`, retry en 429/5xx, respeta rate limits.

---

## Endpoints REST — Motor de Señales y Backtest

### Señales

| Método | Ruta | Descripción |
|--------|------|-------------|
| GET | `/api/freshness/health` | OK/stale report por source |
| GET | `/api/signals/health` | `{timestamp_ms, all_healthy, critical_stale, sources}` |

### Backtest

| Método | Ruta | Descripción |
|--------|------|-------------|
| POST | `/api/backtest/run` | Ejecuta backtest (mode: fast\|precise\|full) |
| GET | `/api/backtest/runs` | Historial de runs |
| GET | `/api/backtest/runs/{id}` | Detalle de un run |
| GET | `/api/backtest/runs/{id}/trades` | Trades de un run |
| GET | `/api/backtest/data-availability` | Verifica datos disponibles para rango+modo |

---

## Bugs de Backtest — ✅ CORREGIDOS (2026-03-20)

Los 4 bugs de timestamp han sido corregidos. Todos los indicadores ahora aceptan `now_ts_s` / `now_ts_ms` como parámetro opcional; si `None`, usan `time.time()` (modo live sin cambio).

| Archivo | Bug | Fix aplicado |
|---------|-----|-------------|
| `aggressive.py` | `_get_rolling()` y `detect_burst()` usaban `time.time()` | `_get_rolling(seconds, now_ts_s=None)`, `detect_burst(now_ts_s=None)`, `get_all_indicators(now_ts_s=None)` |
| `sweep.py` | `get_all_indicators()` usaba `time.time() * 1000` para `sweep_detected` | `get_all_indicators(now_ts_ms=None)` |
| `vwap.py` | `update_trade()` usaba `datetime.now()` para reset de sesión diario | Usa `datetime.fromtimestamp(trade["timestamp"] / 1000)` cuando disponible |
| `price_levels.py` | `_current_period_start()` y `update()` usaban `datetime.now()` | `_current_period_start(period, now)` ahora recibe `now` como parámetro |

**Patrón aplicado:** los métodos con fallback a `time.time()` funcionan en live sin cambio. En backtest, `module.py` pasa `self._last_trade_ts_s` (timestamp del exchange) hacia los sub-calculadores.
