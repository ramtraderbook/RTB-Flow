# RTB-Flow — Diagnóstico Ciclo 22 min: Reporte Phase 2

**Fecha:** 2026-04-18  
**Objetivo:** Instrumentar el backend para identificar el calculador o estructura de memoria responsable del ciclo de degradación/reinicio cada ~22 minutos.

---

## 1. Archivos Modificados

| Archivo | Bloque | Cambio |
|---------|--------|--------|
| `backend/indicators/general/module.py` | A | `[MODULE30-TIMING]` — sub-cronometrado de 6 calculadores en `process_trade_sync` + `on_period_close_sync` |
| `backend/indicators/depth/module.py` | A | `[MODULE32-TIMING]` — sub-cronometrado de 13 calculadores en `_publish_indicators` |
| `backend/utils/indicator_scheduler.py` | B + D | `[MEM-DISCOVER]` al inicio + `[MEM-TRACK]` cada 5 min + `_pending_trades maxlen=50_000` |
| `backend/indicators/orderflow/sweep.py` | D | `maxlen` en `_buffer` (5 000), `_window_5m` (1 000), `_window_15m` (3 000), `_window_1h` (12 000) |
| `backend/indicators/orderflow/aggressive.py` | D | `maxlen` en `_burst_window` (2 000) |
| `backend/engine/liquidations.py` | D | `maxlen` en `_cascade_window` (500) y `_windows` por TF (5 000) |
| `backend/indicators/orderflow/liquidations.py` | D | `maxlen` en `_cascade_window` (500) y `_period_window` lazy-init (5 000) |

Todos los archivos **pasaron validación de sintaxis** con `ast.parse`.

---

## 2. Cómo Filtrar los Logs

Una vez que el backend haya corrido **30–45 minutos** (idealmente cubrir al menos 1.5× el ciclo de 22 min), filtrar con:

```bash
# Sub-tiempos de GeneralModule (calculadores Módulo 3.0)
rg "\[MODULE30-TIMING\]" logs/backend.log

# Sub-tiempos de DepthModule (calculadores Módulo 3.2)
rg "\[MODULE32-TIMING\]" logs/backend.log

# Snapshot de estructuras en memoria al arrancar
rg "\[MEM-DISCOVER\]" logs/backend.log

# Evolución de tamaños de memoria cada 5 minutos
rg "\[MEM-TRACK\]" logs/backend.log

# Deques SIN maxlen (crecimiento ilimitado detectado)
rg "\[MEM-DISCOVER\].*!!!" logs/backend.log

# Scheduler summary existente (ciclo total ms)
rg "\[SCHEDULER\]" logs/backend.log

# Ver todo junto ordenado por timestamp
rg "\[MODULE30-TIMING\]|\[MODULE32-TIMING\]|\[MEM-TRACK\]|\[SCHEDULER\]" logs/backend.log
```

### Formato de cada log

```
[MODULE30-TIMING] cycle=N | top3=[('volume_profile', 45.2ms), ('price_levels', 12.1ms), ('vwap_multiperiod', 8.3ms)] | total=72.4ms
[MODULE32-TIMING] cycle=N | top3=[('heatmap', 18.5ms), ('spoofing', 11.2ms), ('walls', 9.8ms)] | total=52.1ms
[MEM-TRACK] net_positions=288 | oi_short=6 oi_long=48 oi_week=336 | vp_bars_1h=168 vp_bars_4h=42 vp_bars_1D=30 | book_bids=1420 book_asks=1380
[MEM-DISCOVER] net_positions._history (deque, len=288, maxlen=2016) — OK
[MEM-DISCOVER] sweep._buffer (deque, len=0, maxlen=None) — !!!
```

---

## 3. Snapshot de Base de Datos

| Archivo | Tamaño |
|---------|--------|
| `rtbflow.db` | **356 MB** |
| `data/depth_history.db` | **29 MB** |

El tamaño de `rtbflow.db` es preocupante. Tablas probables con mayor peso:
- `metrics_history` — snapshot de indicadores por ciclo
- `aggressive_orders` — trades grandes en tiempo real
- `liquidations` — liquidaciones
- `vp_bar_profiles` — perfiles de volumen por barra y TF
- `vp_naked_vpocs` — VPOCs no tocados (sin cap en DB)

---

## 4. Problemas de Persistencia Identificados (Block C)

### 4.1 Tabla `vp_naked_vpocs` — sin índice + sin límite en DB

- **Query ofensiva:** `SELECT price, timeframe, date_formed, volume FROM vp_naked_vpocs` — **full table scan** sin WHERE ni LIMIT. Se ejecuta en cada reinicio del backend para restaurar estado.
- **Cleanup ofensivo:** `DELETE FROM vp_naked_vpocs WHERE timeframe=? AND id NOT IN (SELECT id ... LIMIT ?)` — DELETE con NOT IN sobre tabla sin índice en `timeframe`.
- **Riesgo:** La tabla crece indefinidamente. El cap `MAX_NAKED_VPOCS` se aplica solo en memoria; si el proceso reinicia, la DB puede tener más filas que el cap en memoria.
- **Recomendación futura:** Agregar `CREATE INDEX idx_vpocs_tf ON vp_naked_vpocs(timeframe)` + añadir `LIMIT` en el SELECT de restore.

### 4.2 `cleanup_vwap_klines` y `cleanup_vp_bars`

- Usan `NOT IN (SELECT ... LIMIT N)` — subquery potencialmente costosa en tablas grandes.
- Actualmente aceptable si el cleanup se ejecuta con baja frecuencia, pero puede empeorar con el crecimiento de `rtbflow.db`.

### 4.3 `signal_history`

- `SELECT * FROM signal_history ORDER BY timestamp DESC LIMIT ?` — cubierto por `idx_signals_ts`. **Sin problema.**

---

## 5. Ranking de Calculadores Sospechosos

### Módulo 3.0 — GeneralModule (`process_trade_sync`)

| Rango | Calculador | Razón de Sospecha |
|-------|------------|-------------------|
| 🔴 1 | `volume_profile.update_trade` | Bucketing complejo + rollover de períodos (daily/weekly/monthly) con escritura a DB. El más probable culpable de spikes. |
| 🟠 2 | `price_levels.update` | State machine de breakout sobre 6 períodos (daily/weekly/monthly/quarterly/semiannual/annual). Potencialmente costoso en ticks rápidos. |
| 🟡 3 | `vwap_multiperiod` | Multi-periodo VWAP con acumulación por barra — moderado. |
| 🟢 4 | `bar_stats` | Solo estadísticas de barra — rápido. |
| 🟢 5 | `ohlcv` | Aggregation simple — rápido. |
| 🟢 6 | `funding` | Solo lectura de funding rate — sin cómputo pesado. |

### Módulo 3.2 — DepthModule (`_publish_indicators`)

| Rango | Calculador | Razón de Sospecha |
|-------|------------|-------------------|
| 🔴 1 | `heatmap` | Acumulador sobre TODOS los niveles de precio del book. O(n_levels) en cada publicación. |
| 🔴 2 | `spoofing` | State machine que compara snapshots consecutivos del book completo. |
| 🟠 3 | `layering` | Similar a spoofing — análisis de patrones en DOM. |
| 🟠 4 | `walls` | Detección de paredes — iteración sobre niveles del book. |
| 🟡 5 | `ltht` | Depende de `walls` — costo compuesto. |
| 🟢 6 | `dom` | Procesamiento de DOM — moderado pero con groupSize. |
| 🟢 7 | `pulling / stacking` | Detección de cambios — relativamente ligeros. |
| 🟢 8 | `ob_depth / flipping / pay_movement / absorption_passive / exhaustion` | Indicadores puntuales — rápidos. |

---

## 6. Deques Sin `maxlen` Corregidos (Block D)

| Archivo | Atributo | `maxlen` Aplicado | Justificación |
|---------|----------|-------------------|---------------|
| `indicator_scheduler.py` | `_pending_trades` | 50 000 | ~5× pico BTC (~10 000 trades/2s) |
| `sweep.py` | `_buffer` | 5 000 | Ventana 500ms @ pico BTC |
| `sweep.py` | `_window_5m` | 1 000 | — |
| `sweep.py` | `_window_15m` | 3 000 | — |
| `sweep.py` | `_window_1h` | 12 000 | — |
| `aggressive.py` | `_burst_window` | 2 000 | Ventana 60s, ~500 órdenes grandes/min |
| `engine/liquidations.py` | `_cascade_window` | 500 | Ventana corta de cascade |
| `engine/liquidations.py` | `_windows` (por TF) | 5 000 | Safety margin |
| `indicators/orderflow/liquidations.py` | `_cascade_window` | 500 | Idem |
| `indicators/orderflow/liquidations.py` | `_period_window` (lazy, por TF) | 5 000 | Idem |

> **Nota:** Los `maxlen` de las ventanas de `sweep.py` (`_window_5m/15m/1h`) tienen comentarios `TODO: revisar maxlen` — sus valores son estimaciones conservadoras y deben validarse contra datos reales de MEM-TRACK.

---

## 7. Próximos Pasos (Phase 3)

1. **Correr el backend 30–45 minutos** con el supervisor normal.
2. **Filtrar logs** con los comandos de la Sección 2.
3. **Identificar el top offender** comparando `[MODULE30-TIMING]` y `[MODULE32-TIMING]` antes y después del ciclo de 22 min.
4. **Verificar crecimiento** con `[MEM-TRACK]` — si alguna estructura crece linealmente, es el culpable de memoria.
5. **Si `volume_profile` domina** → revisar `update_trade` + frecuencia de escritura a DB.
6. **Si `heatmap` domina** → evaluar throttling o reducción del rango de niveles acumulados.
7. **Agregar índice** en `vp_naked_vpocs(timeframe)` si el restore de VP aparece en logs lentos.
