# Niveles Pasivos del DOM (Passive Levels)

> Este archivo cubre la implementación operativa del feature `dom-passive-levels`.
> Para la referencia técnica completa del Módulo 3.2 ver `manual/INDICATOR_MODULES_3X.md`.
> Para la decisión de arquitectura ver `docs/ADR/ADR-passive-levels.md`.

---

## ¿Qué es la tabla de niveles pasivos?

La tabla de **Niveles Pasivos** muestra los niveles del orderbook que tienen una cantidad
estadísticamente anómala **y** han estado presentes de forma continua durante al menos 30 segundos.

A diferencia del `WallDetector` clásico (que detecta walls mediante umbral absoluto + sigma estático),
el tracker de niveles pasivos usa **z-score MAD dinámico** calculado sobre la ventana activa del
book, y filtra activamente el spoofing por tiempo de persistencia. El resultado es una lista de
muros confirmados con información de cuánto tiempo llevan activos.

**Uso operativo:**
- Identificar zonas de soporte/resistencia técnica donde el "dinero grande" tiene órdenes activas.
- Confirmar que un muro no es spoofing (persistencia >= 30s continua).
- Usar los indicadores publicados al registry (`passive_wall_zscore_bid/ask`) como condición de
  convergencia en estrategias YAML.

---

## Algoritmo

### 1. Bucketing

Antes de calcular z-scores, los niveles raw del book se agrupan en buckets de precio fijo según
el preset activo:

```
bucket_price = round(price / bucket_size) * bucket_size
```

Todos los niveles raw que caen en el mismo bucket suman su cantidad. Solo se procesan niveles
dentro de la ventana `[mid_price × (1 - window_pct/100), mid_price × (1 + window_pct/100)]`.

**Nota sobre round() vs floor():** el spec FR-5 menciona "floor-bucketed" pero el design (D3)
especifica `round()` como decisión explícita porque produce agrupación más cercana al nivel real.
La diferencia es invisible en BTCUSDT donde los precios se mueven en intervalos frecuentes. Ver
`docs/ADR/ADR-passive-levels.md` para el análisis completo.

### 2. Z-score MAD robusto **POR BANDA** (v5)

Para cada lado (bid/ask por separado), **dentro de cada banda de distancia al precio**:

```
banda          = banda según distancia(bucket, precio_actual) y PRESET_BANDS[preset]
buckets_banda  = buckets activos en esa banda
mediana        = mediana(buckets_banda)
MAD            = mediana(|qty - mediana| para cada qty en buckets_banda)
sigma_eq       = 1.4826 × MAD                       # equivalente a std bajo normalidad
zscore(qty)    = (qty - mediana) / max(sigma_eq, 0.01)
```

**Por qué bandas:** la liquidez en BTCUSDT está enormemente concentrada cerca del precio. Un
z-score sobre toda la ventana queda dominado por la masa de buckets pegados al precio, y walls
significativos a 2-3% se descartan como "promedio". El banding hace que cada zona compita solo
con sus pares, exponiendo walls institucionales en zonas profundas.

| Preset | Bandas |
|--------|--------|
| TIGHT  | 1 banda: [0, 1%] |
| MEDIUM | 2 bandas: [0, 1%], [1%, 3%] |
| WIDE   | 3 bandas: [0, 1%], [1%, 3%], [3%, 10%] |

**Fallback global para bandas esparsas:** si una banda tiene < `MIN_BAND_POPULATION = 2`
buckets activos, los buckets caen al cómputo de stats GLOBALES del lado (preserva detección
de walls solitarios en zonas profundas).

Se usa MAD (Median Absolute Deviation) en lugar de media+std porque los walls son exactamente
los outliers que se busca detectar — mean+std se contamina con esos outliers y subestima su
importancia. Se calcula **por lado** (bid vs ask independientes) porque la asimetría de liquidez
entre ambos lados es real en mercados de futuros.

Candidatos a nivel pasivo: buckets con `zscore >= 2.0`.

### 3. Tracking de persistencia

Para cada candidato (z >= 2.0), el tracker mantiene:
- `first_seen` — timestamp UNIX (float) de cuando apareció por primera vez con z >= 2.0.
- `last_seen` — último ciclo donde estuvo presente con z >= 2.0.
- `max_qty` — cantidad máxima observada desde `first_seen`.

**Anti-flicker:** si un bucket desaparece por menos de 3 segundos y reaparece, `first_seen`
se reutiliza (no se resetea). Si desaparece por más de 3 segundos, `first_seen` se resetea
al momento de reaparición.

**Limpieza:** buckets cuyo `last_seen` tiene más de 60s de antigüedad se eliminan del tracking.

### 4. Filtro anti-spoofing (30s)

Solo se publican al WS y al IndicatorRegistry los niveles con persistencia continua >= 30s
(`now - first_seen >= 30`). El conteo de persistencia **empieza desde el primer avistamiento**,
no desde los 30s — así el nivel ya tiene su tiempo correcto cuando pasa el filtro.

### 5. Cap de memoria (200 por lado)

El tracker mantiene un máximo de 200 buckets por lado. Cuando se supera el cap, se eviccionan
los buckets con z-score más bajo (no los más antiguos). Esto preserva los muros más importantes
sin importar cuándo aparecieron.

**Nota sobre deque(maxlen=200):** el spec menciona `deque(maxlen=200)` pero el design y la
implementación usan `dict + evict-by-z` — semánticamente superior porque un deque FIFO
eliminaría muros longevos importantes. Ver ADR para la justificación.

---

## Los 3 presets

| Preset  | Bucket | Ventana (cada lado) | Default | Para qué |
|---------|--------|----------------------|---------|----------|
| TIGHT   | $50    | ±1% del mid-price    | No      | Micro-walls cerca del precio (alta resolución) |
| MEDIUM  | $100   | ±3% del mid-price    | Sí      | Walls intradía (zona operativa típica) |
| WIDE    | $250   | ±10% del mid-price   | No      | Análisis de profundidad institucional |

> **v3 — Erratum (calibración real basada en diagnóstico de Binance):** los presets
> originales (±2,5%/±5%/±10%) eran funcionalmente idénticos en cobertura porque
> `@depth@100ms` solo provee acumulación profunda hasta ~3-5% en sesiones largas.
> El esquema actual ($50/$100/$250 con ventanas distintas) hace que cada preset
> muestre datos visualmente distintos: TIGHT zoom fino cerca del precio, WIDE
> captura walls institucionales más alejados. Además `TRACKED_MAX_ABSENCE_S` se
> redujo de 300s (5 min) a 90s (Opción B) — walls qty=0 se eliminan más rápido
> sin perder anti-flicker para micro-cancelaciones.

La preferencia se persiste en `localStorage` bajo la clave `rtbflow_passive_levels_preset`.
Al cambiar preset, se hace fetch REST inmediato al backend y re-render de la tabla.

---

## Bandas de color (Opción A — confirmada)

| Rango z-score    | Color de fondo                | Significado         |
|------------------|-------------------------------|---------------------|
| 2,0 ≤ z < 3,0   | Amber `rgba(245,158,11,0.18)` | Muro moderado       |
| 3,0 ≤ z < 4,0   | Naranja `rgba(249,115,22,0.22)` | Muro importante   |
| z ≥ 4,0          | Rojo `rgba(239,68,68,0.28)`   | Muro crítico        |

**Erratum vs spec FR-9:** el spec original define 4 bandas (sin highlight 2-3σ, amber 3-4σ,
naranja 4-5σ, rojo ≥5σ). El design aprobó la **Opción A** (3 bandas comenzando en 2σ) porque
es más informativa — todos los candidatos pasivos merecen color. Esta es la decisión final.

**Erratum vs spec FR-11 (opacity):** el spec dice `opacity: 0.4` en stale. El design eligió
`opacity: 0.55` para mantener legibilidad sin sacrificar la señal visual de "datos viejos".
Esta es la decisión final.

---

## Las 8 keys del IndicatorRegistry

Publicadas cada ciclo del IndicatorScheduler (cada ~2s):

| Key | Tipo | Descripción |
|-----|------|-------------|
| `passive_wall_zscore_bid` | float | Z-score del muro bid más fuerte activo (0.0 si ninguno) |
| `passive_wall_zscore_ask` | float | Z-score del muro ask más fuerte activo (0.0 si ninguno) |
| `passive_wall_persistence_bid_h` | float | Persistencia del muro bid top, en horas (0.0 si ninguno) |
| `passive_wall_persistence_ask_h` | float | Persistencia del muro ask top, en horas (0.0 si ninguno) |
| `passive_wall_price_bid` | float | Precio del muro bid top (0.0 si ninguno) |
| `passive_wall_price_ask` | float | Precio del muro ask top (0.0 si ninguno) |
| `passive_wall_count_bid` | int | Cantidad de niveles bid con z >= 2.0 activos |
| `passive_wall_count_ask` | int | Cantidad de niveles ask con z >= 2.0 activos |

**Sin sufijo `_{tf}`** — siempre son valores live/actuales.

### Uso en estrategias YAML

```yaml
required_conditions:
  - indicator: "passive_wall_zscore_bid"
    condition: ">="
    value: 3.0
    # No usar 'timeframe:' — no tiene sufijo
```

```yaml
optional_conditions:
  - indicator: "passive_wall_persistence_bid_h"
    condition: ">="
    value: 1.0
    weight: 1
```

---

## Endpoint REST

### GET /api/dom/passive-levels

Snapshot instantáneo de los niveles pasivos activos.

**Parámetros:**
- `preset` (query, opcional) — `TIGHT` | `MEDIUM` | `WIDE`. Default: preset activo en el tracker.

**Nota:** pasar un preset diferente al activo cambia el preset global del tracker como side-effect.
El frontend usa este comportamiento intencionalmente para sincronizar al cambiar preset.

**Respuesta:**
```json
{
  "preset": "MEDIUM",
  "bucket_size": 100,
  "window_pct": 1.5,
  "min_persistence_seconds": 30,
  "current_price": 96500.0,
  "bids": [
    {
      "price": 96000.0,
      "qty": 12.34,
      "zscore": 3.21,
      "persistence_seconds": 7320.5,
      "first_seen_ts": 1746647634000,
      "max_qty": 13.10
    }
  ],
  "asks": []
}
```

---

## Evento WS `passive_levels_update`

Emitido a 1Hz (throttle via coalescing en `ws_server.py`).

```json
{
  "type": "passive_levels_update",
  "data": {
    "ts": 1746651234567,
    "current_price": 96500.0,
    "preset": "MEDIUM",
    "bucket_size": 100,
    "window_pct": 1.5,
    "min_persistence_seconds": 30,
    "bids": [
      {
        "price": 96000.0,
        "qty": 12.34,
        "zscore": 3.21,
        "persistence_seconds": 7320.5,
        "first_seen_ts": 1746647634000,
        "max_qty": 13.10
      }
    ],
    "asks": []
  }
}
```

Payload típico: 20 niveles × ~120 bytes ≈ 2,5 KB. Siempre bajo 5 KB.

Si no hay niveles elegibles, se envía igualmente con `bids: []` y `asks: []` para que el
frontend pueda distinguir "sin muros" de "conexión perdida".

---

## Restauración SQLite al arranque

Al iniciar el backend, `DepthModule.initialize()` lanza un background task que:

1. Espera hasta 30s a que llegue el primer precio del stream.
2. Consulta `depth_history.db` (tablas `depth_snapshots` + `depth_levels`, WAL mode).
3. Reconstruye `first_seen` para cada bucket que apareció en los últimos 14 días con al
   menos 5 apariciones (≈2,5 minutos en grid de 30s).
4. Pre-popula el tracking interno — muros que ya existían antes del restart aparecen
   inmediatamente con su persistencia histórica real.

La query es read-only, usa los índices existentes (`idx_snapshots_timestamp`,
`idx_levels_snapshot`) y completa en < 200ms típicamente.

Si la DB no existe o falla la query, el tracker arranca limpio (sin historial) y loguea
un warning — no hay crash.

---

---

## Tracked Walls (v2)

### ¿Qué es un wall TRACKED?

Un wall pasa al estado **TRACKED** cuando cumple dos condiciones simultáneamente:
- `zscore >= 2.0` (z-score MAD por encima del umbral)
- Persistencia continua `>= 30 segundos` (anti-spoofing ya validado)

Una vez TRACKED, el muro **permanece visible en la tabla aunque su z-score caiga momentáneamente** por debajo del umbral. Esto resuelve el problema del "parpadeo": las órdenes individuales dentro de un nivel de precio entran y salen del book en milisegundos, pero eso no significa que el muro haya desaparecido operativamente.

### Cuándo se elimina un wall TRACKED

Un bucket TRACKED solo se elimina bajo dos condiciones de desgaste persistente:

| Condición | Umbral | Descripción |
|-----------|--------|-------------|
| Ausencia total | `qty = 0` por > **5 minutos** | Las órdenes que sostenían el muro fueron canceladas o ejecutadas |
| Reducción extrema | `qty < 20% del peak_qty` por > **3 minutos** | El muro fue consumido sustancialmente y no se repuso |

Si la qty se recupera antes de que venza el timer, el contador se resetea y el wall permanece.

### Las nuevas columnas

La tabla muestra 6 columnas en v2 (antes eran 4):

| Columna | Descripción |
|---------|-------------|
| **Precio** | Precio del bucket (agrupado según preset) |
| **Qty** | Cantidad actual en el nivel |
| **Peak** | Cantidad máxima observada desde `first_seen`. Solo crece, nunca decrece |
| **%** | `qty / peak_qty` como porcentaje. Color según desgaste del muro |
| **z↕** | Z-score MAD + indicador de tendencia (↑/=/↓) |
| **Persist.** | Tiempo desde `first_seen` |

### Color coding de la columna %

| Rango | Color de celda | Significado |
|-------|----------------|-------------|
| `>= 80%` | Sin highlight | Wall intacto — las órdenes siguen activas |
| `50% <= x < 80%` | Amber `rgba(245,158,11,0.18)` | Wall siendo consumido |
| `< 50%` | Naranja `rgba(249,115,22,0.22)` | Wall reducido sustancialmente |

### Trend indicator

El campo `trend` en el payload WS indica si la qty del nivel está creciendo o cayendo entre ciclos consecutivos:

| Valor | Símbolo | Color | Descripción |
|-------|---------|-------|-------------|
| `+1` | `↑` | Verde `#22c55e` | qty creció > 5% vs ciclo anterior |
| `0` | `=` | Gris `#94a3b8` | qty estable (cambio < 5%) |
| `-1` | `↓` | Naranja `#f97316` | qty cayó > 5% vs ciclo anterior |

El threshold del 5% evita ruido por fluctuaciones mínimas de centavos de BTC.

### Anti-flicker: por qué los walls ahora persisten

**Antes (v1):** cuando la qty de un nivel bajaba momentáneamente (por una ejecución parcial o actualización del book), el z-score caía y el wall desaparecía de la tabla. Al volver a subir, reaparecía — creando el efecto de parpadeo.

**Ahora (v2):** una vez que el wall ha sido TRACKED (confirmado como muro real por z >= 2.0 durante 30s), la tabla lo muestra continuamente. El z-score sigue computándose en cada ciclo (y se muestra en la columna z↕), pero ya no es el criterio de visibilidad. El muro solo desaparece si el desgaste es sostenido (5 min sin qty, o 3 min por debajo del 20% del peak).

---

## Limitaciones conocidas

- **Solo modo live.** El tracker NO se instancia en el backtester. Los indicadores del
  IndicatorRegistry para passive walls no están disponibles en backtests `fast`/`precise`/`full`.
- **Preset global.** Cambiar el preset via REST/frontend cambia el estado global del tracker.
  Si dos usuarios están conectados, el último en cambiar preset "gana".
- **Sin historial multi-preset.** El tracking de persistencia se basa en el preset activo.
  Cambiar preset resetea la ventana y los buckets fuera de la nueva ventana se descartan.
- **14 días de historia.** La restauración SQLite cubre solo 14 días. Muros que llevan más
  de 14 días activos se reconstruyen con `first_seen` = hace 14 días (cota inferior).
- **Primer arranque sin datos.** Si `depth_history.db` está vacío o no existe, el tracker
  arranca sin `first_seen` histórico y los muros empiezan a acumular persistencia desde cero.

---

## Checklist de validación visual manual (T8.4)

Para validar el feature completo en entorno real con backend live:

1. **Arrancar supervisor:**
   ```bash
   python scripts/supervisor.py start
   ```

2. **Verificar tabla en col 3:**
   - Abrir `http://localhost:5173` en el navegador.
   - La columna 3 debe mostrar FootprintLive (60%) + PassiveLevels (40%) en stack vertical.
   - La tabla de niveles pasivos debe aparecer con encabezado "PASSIVE LEVELS" y botones
     TIGHT / MEDIUM / WIDE.

3. **Cambiar preset:**
   - Hacer clic en TIGHT → tabla debe refrescar con ventana ±1% y buckets de $50.
   - Hacer clic en WIDE → ventana ±5% y buckets de $250.
   - Verificar que `localStorage['rtbflow_passive_levels_preset']` cambia en DevTools.

4. **WS stale (WS desconectado):**
   - Detener el backend: `python scripts/supervisor.py stop`.
   - La tabla debe seguir mostrando los últimos datos pero con opacity reducida (~0,55).
   - Debe aparecer el label "Reconectando…" en el header de la tabla.
   - Los datos NO deben limpiarse.

5. **Recovery tras reconexión:**
   - Volver a iniciar el backend.
   - Cuando el WS reconecta, opacity vuelve a 1.0 y el label "Reconectando…" desaparece.

6. **Color coding:**
   - Con el mercado activo, buscar un nivel en la tabla con z >= 4.0 → fondo rojo.
   - Nivel con 3.0 <= z < 4.0 → fondo naranja.
   - Nivel con 2.0 <= z < 3.0 → fondo amber/amarillo.

7. **Persistencia:**
   - Observar que los niveles muestran tiempo de persistencia (e.g., "2h 15m", "45m", "30s").
   - Ningún nivel debería aparecer con persistencia < 30s (filtro anti-spoofing).

---

## Erratum v4 — Peak decay, preset reset, columna Peak Age y tooltips

### 1. Cambio de WIDE: ±5% → ±10%

En v3 WIDE usaba `window_pct = 5.0`. En v4 se bumpeó a `10.0`:

```python
PRESETS = {
    "TIGHT":  ( 50.0,  0.5),
    "MEDIUM": (100.0,  1.5),
    "WIDE":   (250.0, 10.0),  # antes 5.0
}
```

**Motivación:** el usuario necesita análisis de profundidad institucional hasta ±10% del precio.
Con WIDE la ventana cubre $180.000–$220.000 cuando BTC está a $200.000, revelando muros
institucionales alejados que el preset MEDIUM no alcanza.

### 2. Bug fix: cambio de preset limpia buckets

**Problema:** `set_preset()` solo llamaba `_purge_out_of_window()` al cambiar preset. Eso
dejaba buckets con `bucket_size` del preset anterior — los mismos precios se agregan a buckets
de $100 cuando el nuevo preset es $250, creando duplicados silenciosos y keys inconsistentes.

**Solución:** al cambiar preset, limpiar todo desde cero:

```python
def set_preset(self, preset):
    ...
    self._bid_buckets.clear()
    self._ask_buckets.clear()
    self._recently_removed.clear()
```

El frontend ya hacía fetch REST inmediato al cambiar preset, por lo que el repoblado es
instantáneo sin percibir el gap.

### 3. Peak decay después de 4h sin actualizar el peak

**Problema:** un wall cuyo `peak_qty` se midió hace muchas horas (ej: una ballena que retiró
su orden) mantenía ese peak como referencia, haciendo que el `% restante` (qty/peak_qty) fuera
artificialmente bajo y el wall pareciera "casi consumido" cuando en realidad ya no hay referencia
válida.

**Solución:** nuevo campo `peak_seen_at` en `BucketInfo` y constante `PEAK_DECAY_AFTER_S = 14400`:

- `peak_seen_at` se inicializa al crear el bucket y **solo se actualiza cuando qty > peak_qty** (no en cada ciclo).
- Después de 4h sin tocarse: `peak_qty = max(qty * 1.5, qty)` — decay suave que mantiene un
  pequeño buffer por encima de la qty actual.

### 4. Nueva columna Peak Age

La tabla pasó de 6 a 7 columnas: **Precio | Qty | Peak | Peak Age | % | z↕ | Persist.**

`peak_age_seconds` se serializa en el payload WS/REST. El frontend formatea y colorea:

| Rango       | Color   | Significado |
|-------------|---------|-------------|
| < 30m       | `#94a3b8` gris | Peak fresco |
| 30m–2h      | `#cbd5e1` gris claro | Peak reciente |
| 2h–4h       | `#f59e0b` amber | Peak envejeciendo |
| >= 4h       | `#f97316` naranja | Peak en decay automático |

### 5. Tooltips educativos

5 headers tienen tooltip: **Peak**, **Peak Age**, **%**, **z↕**, **Persist.**
Patrón copiado de `TradeActivityTable.jsx`: `ColumnTooltip` con `createPortal` a `document.body`
para evitar clipping por `overflow: hidden`.

---

## Erratum v5 — Z-score por bandas de distancia (anti-aplastamiento)

### Problema detectado

El cálculo de z-score MAD sobre toda la ventana del preset **"aplastaba" walls
significativos en zonas profundas**. En BTCUSDT la liquidez está enormemente
concentrada cerca del precio (market making denso), entonces:

- La mediana global y el MAD están dominados por buckets cercanos al precio
- Walls a 2-3% del precio (institucionales medianos) quedaban con z-score bajo
- Solo aparecían los **monstruos** cerca del precio, perdiendo profundidad

### Solución: bandas de distancia independientes

Cada preset define un set de bandas. El z-score se computa **dentro de cada
banda** — los buckets compiten solo con sus pares de la misma zona.

| Preset | Bandas |
|--------|--------|
| TIGHT  | 1 banda: [0, 1%] |
| MEDIUM | 2 bandas: [0, 1%], [1%, 3%] |
| WIDE   | 3 bandas: [0, 1%], [1%, 3%], [3%, 10%] |

Constante `MIN_BAND_POPULATION = 2`: si una banda tiene menos de 2 buckets
activos, sus buckets caen en **fallback a stats globales del lado** (preserva
detección de walls aislados en zonas profundas que de otra forma quedarían sin
comparación estadística).

### Resultado operativo

- **Walls a 2-3% (MEDIUM)** que antes se descartaban ahora aparecen
- **Walls a 5-8% (WIDE)** son visibles cuando hay liquidez institucional ahí
- Sin umbrales hardcoded en BTC: cada banda ajusta su threshold según su población
- En zonas con masa similar de market making (ej: rangos de consolidación), el
  comportamiento es idéntico al z-score global (todos dentro de una sola banda)

---

## Erratum v6 — Outer-pool fallback para bandas esparsas (Opción C)

### Problema detectado tras v5

Con z-score por banda implementado (v5), las bandas con menos de `MIN_BAND_POPULATION = 2`
buckets caían en fallback a stats globales del lado. Pero las stats globales **incluyen
band 0** (la zona dense de market making) — el problema original que v5 buscaba resolver.

Resultado: en WIDE con preset ±10%, walls solitarios genuinos en band 2 (3-10% del
precio) seguían sin destacar porque el global aplastaba sus z-scores.

### Solución v6 — Pool de bandas externas (Opción C)

Cuando una banda es esparsa, se usa un fallback **inteligente**:

1. **WIDE (3 bandas)**: si banda 1 o 2 es esparsa, se computa un **outer pool** = pool
   de buckets activos en bandas 1+ (excluyendo band 0). Este pool refleja la liquidez
   típica fuera de la zona de market making → walls solitarios en bandas profundas
   compiten contra una baseline realista.

2. **MEDIUM/TIGHT (1-2 bandas)**: no hay "outer pool" porque solo hay 1-2 bandas en total.
   Se mantiene el fallback global (comportamiento v5).

3. **Fallback final**: si el outer pool resulta esparso también (<2 buckets total entre
   bandas 1+), se cae a stats globales del lado. Caso edge.

### Resultado operativo esperado

- En WIDE, walls institucionales aislados en bandas profundas (band 2 ≥ 3% del precio)
  ahora qualifican comparados contra la liquidez típica de bandas no-cercanas.
- En MEDIUM y TIGHT no hay cambio (no aplica el problema).
