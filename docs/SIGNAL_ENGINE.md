# Motor de Señales — Detalle Técnico

> Este archivo contiene detalles de implementación. Para la visión general, ver `CLAUDE.md` en la raíz.

---

## Arquitectura del Motor de Señales

### Sistema de Convergencia de Indicadores (v1.0)

El Motor de Señales de RTB-Flow v1.0 evalúa estrategias usando **convergencia directa de indicadores**, reemplazando el antiguo sistema de Scorecard + Pesos P1/P2/P3 + Conviction Score.

**Componentes:**

| Componente | Responsabilidad |
|------------|-----------------|
| `ContextEvaluator` | Calcula Market Mode (TRENDING_BULLISH, TRENDING_BEARISH, RANGE, TRANSITION). Se cachea al cierre de vela 4H. |
| `TriggerEvaluator` | Evalúa `required_conditions` (AND) + `optional_conditions` (N de M). Se ejecuta cada 5s. |
| `Signal` | Resultado: LONG / SHORT / HOLD con convergence_score para position sizing. |

**Flujo de evaluación:**

```
IndicatorRegistry
       │
       ▼
ContextEvaluator.evaluate() → Market Mode (cacheado hasta cierre 4H)
       │
       ▼
TriggerEvaluator.evaluate_strategy()
       │
       ├── required_conditions → TODAS deben ser True (AND)
       │
       ├── optional_conditions → min_required de M deben ser True (N de M)
       │
       └── Signal: LONG/SHORT/HOLD
```

---

## Signal Freshness (FreshnessTracker)

- **Archivo:** `backend/signals/freshness.py` — `FreshnessTracker`, `FreshnessConfig`, `INDICATOR_SOURCE_MAP`, `get_source_for_indicator()`
- **Thresholds críticos:** `aggTrade` max_age=10s, `depth` max_age=5s. Si cualquiera de los dos está stale → modo HOLD, no se abren posiciones nuevas.
- **Thresholds no críticos:** `markPrice` 10s, `open_interest` 180s (3 min), `top_traders` 900s (15 min), `bar_close_5m` 330s, `bar_close_15m` 930s, `bar_close_1h` 3630s, `bar_close_4h` 14700s (4h+5min).
- **Comportamiento con datos stale:**
  - Nivel 1 (critical stale): TriggerEvaluator retorna HOLD antes de evaluar condiciones.
  - Nivel 2 (non-critical stale): la condición afectada se omite de `active_conds`. Si quedan menos condiciones opcionales cumplidas que `min_required` → HOLD natural.
  - ExitManager: aggTrade stale → solo context_invalidation ejecuta; depth stale → trailing y tape exhaustion deshabilitados (SL/TP siguen activos con precio congelado).
- **Backtest:** todos los checks son no-ops. En `engine.py`: guard `_backtest_mode=True`. En TriggerEvaluator/ExitManager: `freshness_tracker=None`.
- **Wiring en main.py:** `touch_source("aggTrade")` en `_on_trade`, `touch_source("depth")` en `_on_depth`, `touch_source("markPrice")` en `_on_mark_price`, `touch_source("bar_close_{tf}")` en `_on_period_close`, `touch_source("open_interest")` en `_oi_update_callback`.
- **REST:** `GET /api/freshness/health` — OK/stale report. `GET /api/signals/health` — formato frontend `{timestamp_ms, all_healthy, critical_stale, sources}`.
- **WebSocket:** `data_health_alert` — emitido via `check_transitions()` en cada `evaluate()` solo cuando CAMBIA el estado de un source (fresh→stale o stale→fresh). No hay spam en cada tick.

---

## Sistema de Salidas (ExitManager)

7 mecanismos evaluados en prioridad estricta:
1. **Stop Loss hit** (fix crítico: ahora se monitorea en live, antes no se hacía)
2. **Take Profit 1** (parcial: cierra tp1_close_pct%, default 50%)
3. **Take Profit 2** (cierra el restante — Signal.take_profit_2 ahora funciona)
4. **Trailing Stop** (breakeven | percentage | structure VPOC/VWAP)
5. **Invalidación de contexto** (Market Mode cambió a modo no permitido)
6. **Max hold time** (timeout configurable para scalping)
7. **Tape exhaustion** (señal del Módulo 3.2, solo cierra en profit)

- Exit conditions YAML (liq_cascade, delta flip) siguen funcionando como complemento
- Trailing structure: mueve SL al VPOC 5m/15m o VWAP. NUNCA retrocede.
- OpenPosition reemplaza los primitivos position_open/position_strategy con estado completo (entry_price, current_sl, tp1_hit, remaining_pct, trailing_activated)
- Configurado por estrategia en sección exit_config del YAML

### Flujo de evaluate()

```
evaluate() cada 5s
    │
    ├── [1] ¿Contexto válido? → Si no: _update_context() → ContextState
    │
    ├── [2] ¿Posición abierta?
    │       ├── ExitManager.check_exit() → 7 mecanismos en prioridad
    │       │   ├── SL hit → cerrar 100%
    │       │   ├── TP1 hit → cerrar 50% (partial), mantener posición
    │       │   ├── TP2 hit → cerrar restante
    │       │   ├── Trailing → actualizar SL, verificar hit
    │       │   ├── Contexto invalidado → cerrar 100%
    │       │   ├── Max hold time → cerrar 100%
    │       │   └── Tape exhaustion → cerrar 100% (solo en profit)
    │       └── Si ExitManager no cerró → _check_exit_conditions() YAML
    │
    └── [3] Sin posición → evaluar triggers por estrategia

Cierre vela 4H → fuerza _update_context() → nuevo ContextState
```

---

## Position Sizing — Basado en Convergencia

El tamaño de posición se calcula a partir del convergence score:

```python
def calculate_position_pct(base_pct: float, per_extra: float, max_pct: float,
                          optional_passed: int, min_required: int,
                          required_all_passed: bool) -> float:
    if not required_all_passed:
        return 0.0  # No signal without all required
    
    extras = max(0, optional_passed - min_required)
    size = base_pct + (extras * per_extra)
    return min(size, max_pct)
```

**Ejemplo:** base=1.0%, per_extra=0.25%, max=2.5%, min_required=2, optional_passed=4
→ size = 1.0 + (4-2)*0.25 = 1.5%

---

## Conexión a Binance

- Usar `websockets` directamente, NO python-binance (control total sobre reconexión)
- Combined stream URL para 4 streams simultáneos
- Reconexión automática con backoff exponencial (5s → 60s máx)
- REST con `httpx.AsyncClient`, retry en 429/5xx, respeta rate limits

## Indicadores

- Todos heredan de `BaseIndicatorModule` (interfaz estándar)
- Se registran en `IndicatorRegistry` (acceso uniforme)
- `process_trade()` en sub-calculadores es O(1) — cálculos pesados solo al cierre de periodo
- El state del frontend es anidado: `indicators: { general: {}, orderflow: {}, depth: {} }`
- Alertas P1 (absorción, squeeze, cascada, sweep) llegan como mensajes WS separados
- `initialize_for_backtest()` disponible en General, OrderFlow y DepthModule (NO hace requests REST)

---

## Backtesting

- Instancias FRESCAS de indicadores y motor (no reutiliza las del live)
- **3 modos:**
  - `fast`: klines 1m (~0,5 MB/día) — rápido, sin Módulo 3.2. `indicator_update_interval=60s`.
  - `precise`: aggTrades vectorizado (~300 MB/día) — tick-by-tick, sin Módulo 3.2. `indicator_update_interval=5s`.
  - `full`: aggTrades + depth snapshots 1s — igual que precise + Módulo 3.2 activo. Requiere datos del DepthHFRecorder en `data/btcusdt/depth_snapshots/`. `indicator_update_interval=5s`.
- Datos descargados via Binance Data Vision (bulk, sin rate limits)
- `initialize_for_backtest()` en todos los módulos — NO hace requests REST
- CLI independiente: funciona sin levantar el servidor web
- Si se selecciona `full` sin datos de depth → mensaje de error claro con rango disponible

### Optimización: ContextEvaluator Caché Binario

El `ContextEvaluator` implementa un protocolo de caché para evitar cálculos pesados en cada tick:

1. **Primera evaluación:** calcula y cachea el `ContextState` completo (Market Mode)
2. **Evaluaciones siguientes:** retorna el caché inmediatamente si el timestamp no cruzó un boundary de vela 4H
3. **Recálculo:** solo cuando se cierra una nueva vela 4H (~cada 4 horas UTC: 00:00, 04:00, 08:00, 12:00, 16:00, 20:00)

**Beneficio:** reduce drásticamente el tiempo de backtesting (evita recalcular Market Mode en cada tick).

### Optimización: Logs en Backtest

- En modo backtest (`_backtest_mode=True`), señales HOLD son `DEBUG` (silenciosas)
- Señales LONG/SHORT siguen siendo `INFO` (visibles para debugging)
- En live mode, todas las señales son `INFO` (sin cambios)

---

## Endpoints REST — Motor de Señales y Backtest

### Señales
| Método | Ruta | Descripción |
|--------|------|-------------|
| GET | `/api/freshness/health` | OK/stale report |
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
|---|---|---|
| `aggressive.py` | `_get_rolling()` y `detect_burst()` usaban `time.time()` | `_get_rolling(seconds, now_ts_s=None)`, `detect_burst(now_ts_s=None)`, `get_all_indicators(now_ts_s=None)` |
| `sweep.py` | `get_all_indicators()` usaba `time.time() * 1000` para `sweep_detected` | `get_all_indicators(now_ts_ms=None)` |
| `vwap.py` | `update_trade()` usaba `datetime.now()` para reset de sesión diario | Usa `datetime.fromtimestamp(trade["timestamp"] / 1000)` cuando disponible |
| `price_levels.py` | `_current_period_start()` y `update()` usaban `datetime.now()` | `_current_period_start(period, now)` ahora recibe `now` como parámetro |

**Patrón aplicado:** los métodos con fallback a `time.time()` funcionan en live sin cambio. En backtest, `module.py` pasa `self._last_trade_ts_s` (timestamp del exchange) hacia los sub-calculadores.
