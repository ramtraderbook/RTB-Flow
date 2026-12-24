# DOM Panel — Passive Levels & OB Changes

Panel inferior de la columna 3 en TradingPage. Contiene **tres tabs** que comparten UI y se complementan operativamente:

- **PASSIVE LEVELS** — foto del estado ACTUAL del orderbook: muestra paredes (walls) activas con z-score MAD por banda y persistencia mínima de 30 segundos.
- **OB CHANGES** — flujo NETO acumulado por nivel en ventanas de 1h, 4h, 12h o 1D: cambio neto = qty(final) − qty(inicial).
- **LIQUIDITY** — heatmap precio×tiempo de liquidez del orderbook (ver sección Liquidity Heatmap más abajo).

Son **complementarias, no redundantes**: Passive Levels te dice *dónde están las paredes ahora*; OB Changes te dice *cómo se construyeron* en las últimas N horas.

> Para arquitectura del recorder y supervisor 24/7: [`DEPTH_AND_SUPERVISOR.md`](DEPTH_AND_SUPERVISOR.md).
> Para el módulo 3.2 completo: [`../manual/INDICATOR_MODULES_3X.md`](../manual/INDICATOR_MODULES_3X.md).
> Para la decisión arquitectónica de Passive Levels: [`ADR/ADR-passive-levels.md`](ADR/ADR-passive-levels.md).

---

## Estructura UI compartida

### Wrapper `frontend/src/components/DomPanel.tsx`

Renderiza el header con tab switcher **PASSIVE LEVELS / OB CHANGES / LIQUIDITY** y monta condicionalmente uno de los tres componentes body. La tab activa se persiste en `localStorage` bajo `rtbflow_dom_panel_tab`.

```
┌─ PASSIVE LEVELS │ OB CHANGES │ LIQUIDITY ───┐
├──────────────────────────────────────────────┤
│ (preset / window / bucket selector)           │
├──────────────────────────────────────────────┤
│                                              │
│   (tabla — asks arriba, pivot, bids abajo)   │
│                                              │
└──────────────────────────────────────────────┘
```

### Layout de ambas tablas

Ambas usan el mismo patrón:
- **Asks arriba** (precios > current_price), descendentes por precio.
- **Fila pivote dorada** con el precio actual.
- **Bids abajo** (precios < current_price), descendentes por precio.
- **Botón ⊕** en el header centra el scroll en la fila del precio actual.
- Cuando el WS está desconectado, opacity reduce a 0,55 y aparece label "Reconectando…".

---

## Tab 1 — Passive Levels

> Implementación operativa de `dom-passive-levels`. Tabla de **niveles del orderbook estadísticamente anómalos + persistentes ≥ 30s**.

A diferencia del `WallDetector` clásico (umbral absoluto + sigma estático), el tracker de niveles pasivos usa **z-score MAD dinámico** calculado por banda de distancia al precio, y filtra activamente el spoofing por persistencia.

**Uso operativo**:
- Identificar zonas de soporte/resistencia técnica donde el "dinero grande" tiene órdenes activas.
- Confirmar que un muro no es spoofing (persistencia ≥ 30s continua).
- Usar los indicadores publicados al registry (`passive_wall_zscore_bid/ask`) como condición de convergencia en estrategias YAML.

### Algoritmo

**1. Bucketing**

Antes de calcular z-scores, los niveles raw del book se agrupan en buckets de precio fijo según el preset activo:

```
bucket_price = round(price / bucket_size) * bucket_size
```

Solo se procesan niveles dentro de `[mid × (1 − window_pct/100), mid × (1 + window_pct/100)]`.

**2. Z-score MAD robusto POR BANDA (v5)**

Para cada lado (bid/ask por separado), **dentro de cada banda de distancia al precio**:

```
banda          = banda según distancia(bucket, precio_actual) y PRESET_BANDS[preset]
buckets_banda  = buckets activos en esa banda
mediana        = mediana(buckets_banda)
MAD            = mediana(|qty − mediana| para cada qty en buckets_banda)
sigma_eq       = 1.4826 × MAD
zscore(qty)    = (qty − mediana) / max(sigma_eq, 0.01)
```

**Por qué bandas**: la liquidez en BTCUSDT está concentrada cerca del precio. Un z-score sobre toda la ventana queda dominado por buckets cercanos al precio, y walls a 2-3% se descartan como "promedio". El banding expone walls institucionales en zonas profundas.

| Preset  | Bandas                                       |
|---------|----------------------------------------------|
| TIGHT   | 1 banda: [0, 1%]                             |
| MEDIUM  | 2 bandas: [0, 1%], [1%, 3%]                  |
| WIDE    | 3 bandas: [0, 1%], [1%, 3%], [3%, 10%]       |

**Fallback para bandas esparsas (v6)**:
- Si una banda tiene < `MIN_BAND_POPULATION = 2` buckets activos, los buckets caen a fallback.
- En **WIDE**: outer-pool (buckets de bandas 1+, excluye band 0) para evitar contaminación de la masa de market making.
- En **MEDIUM/TIGHT**: fallback a stats globales del lado.

Candidatos a nivel pasivo: buckets con `zscore >= 2.0`.

**3. Tracking de persistencia**

Para cada candidato, el tracker mantiene:
- `first_seen` — timestamp UNIX de cuando apareció por primera vez con z >= 2.0.
- `last_seen` — último ciclo donde estuvo presente.
- `max_qty` (peak_qty) — cantidad máxima desde first_seen.
- `peak_seen_at` — cuándo se midió ese peak (decay después de 4h).

**Anti-flicker**: si un bucket desaparece < 3 segundos y reaparece, `first_seen` se reutiliza. Si desaparece más, se resetea.

**4. Filtro anti-spoofing (30s)**

Solo se publican al WS y al IndicatorRegistry niveles con persistencia continua ≥ 30s. El conteo empieza desde el primer avistamiento — así el nivel ya tiene su tiempo correcto cuando pasa el filtro.

**5. Cap de memoria (200 por lado)**

Cuando se supera el cap, se evictan los buckets con z-score más bajo (no los más antiguos). Esto preserva los muros más importantes sin importar cuándo aparecieron.

**6. Tracked walls (v2)**

Una vez que un wall pasa al estado TRACKED (z ≥ 2.0 + persistencia ≥ 30s), permanece visible aunque su z-score caiga momentáneamente. Solo se elimina si:
- `qty = 0` por > 5 minutos, o
- `qty < 20% del peak_qty` por > 3 minutos.

Esto resuelve el parpadeo: las órdenes individuales entran y salen en milisegundos, pero eso no significa que el muro haya desaparecido operativamente.

### Los 3 presets

| Preset  | Bucket | Ventana (cada lado) | Default | Uso |
|---------|--------|----------------------|---------|-----|
| TIGHT   | $50    | ±0,5% del mid-price  | No      | Micro-walls cerca del precio |
| MEDIUM  | $100   | ±1,5% del mid-price  | Sí      | Walls intradía (zona operativa) |
| WIDE    | $250   | ±10% del mid-price   | No      | Análisis de profundidad institucional |

Preferencia persistida en `localStorage` bajo `rtbflow_passive_levels_preset`. Al cambiar preset, fetch REST inmediato + repoblado del tracking.

### Columnas y color coding

Tabla de 7 columnas: **Precio | Qty | Peak | Peak Age | % | z↕ | Persist.**

**Bandas de color del z-score (Opción A — confirmada)**:

| Rango z-score    | Color de fondo                  | Significado         |
|------------------|---------------------------------|---------------------|
| 2,0 ≤ z < 3,0    | Amber `rgba(245,158,11,0.18)`   | Muro moderado       |
| 3,0 ≤ z < 4,0    | Naranja `rgba(249,115,22,0.22)` | Muro importante     |
| z ≥ 4,0          | Rojo `rgba(239,68,68,0.28)`     | Muro crítico        |

**Color de la columna %** (qty/peak):

| Rango          | Color de celda                  | Significado            |
|----------------|---------------------------------|------------------------|
| ≥ 80%          | Sin highlight                   | Wall intacto           |
| 50-80%         | Amber                           | Wall siendo consumido  |
| < 50%          | Naranja                         | Wall reducido          |

**Trend indicator** (qty vs ciclo anterior, threshold 5%):

| Valor | Símbolo | Color   | Descripción |
|-------|---------|---------|-------------|
| `+1`  | `↑`     | Verde   | qty creció > 5% |
| `0`   | `=`     | Gris    | qty estable    |
| `-1`  | `↓`     | Naranja | qty cayó > 5%  |

**Color del Peak Age**:

| Rango   | Color          | Significado |
|---------|----------------|-------------|
| < 30m   | Gris dim       | Peak fresco |
| 30m-2h  | Gris claro     | Peak reciente |
| 2h-4h   | Amber          | Peak envejeciendo |
| ≥ 4h    | Naranja        | Peak en decay automático |

### Las 8 keys del IndicatorRegistry

Publicadas cada ~2s (ciclo del IndicatorScheduler):

| Key | Tipo | Descripción |
|-----|------|-------------|
| `passive_wall_zscore_bid` | float | Z-score del muro bid más fuerte (0.0 si ninguno) |
| `passive_wall_zscore_ask` | float | Z-score del muro ask más fuerte |
| `passive_wall_persistence_bid_h` | float | Persistencia del muro bid top, en horas |
| `passive_wall_persistence_ask_h` | float | Persistencia del muro ask top, en horas |
| `passive_wall_price_bid` | float | Precio del muro bid top |
| `passive_wall_price_ask` | float | Precio del muro ask top |
| `passive_wall_count_bid` | int   | Cantidad de niveles bid con z >= 2.0 activos |
| `passive_wall_count_ask` | int   | Cantidad de niveles ask con z >= 2.0 activos |

**Sin sufijo `_{tf}`** — siempre son valores live/actuales.

### Endpoint REST

**`GET /api/dom/passive-levels`**

Parámetros: `preset` (opcional, `TIGHT` | `MEDIUM` | `WIDE`). Snapshot instantáneo de los top-10 walls.

Pasar un preset diferente al activo cambia el preset global del tracker (side-effect intencional para sincronizar al cambiar desde el frontend).

### Evento WS `passive_levels_update`

Emitido a 1Hz (throttle via coalescing en `ws_server.py`). Payload ~2,5 KB típico (siempre < 5 KB). Si no hay niveles elegibles, se envía con `bids: []` y `asks: []` para distinguir "sin muros" de "conexión perdida".

### Restauración SQLite al arranque

`DepthModule.initialize()` lanza un background task que reconstruye `first_seen` para cada bucket que apareció en los últimos 14 días con ≥ 5 apariciones. Query read-only sobre `depth_snapshots` + `depth_levels` (WAL mode, índices existentes). Completa en < 200ms típicamente.

Si la DB no existe o falla, el tracker arranca limpio (sin historial) y loguea warning — no hay crash.

### Limitaciones

- **Solo modo live**. El tracker NO se instancia en el backtester. Los indicadores no están disponibles en backtests `fast`/`precise`/`full`.
- **Preset global**. Cambiar preset via REST cambia el estado global. Si dos usuarios están conectados, el último gana.
- **Sin historial multi-preset**. Cambiar preset resetea la ventana.
- **14 días de historia**. Muros más viejos se reconstruyen con `first_seen` = hace 14 días.

---

## Tab 2 — OB Changes

> Tabla de **flujo neto** del orderbook por nivel de precio en ventanas configurables. Lee `depth_history.db` on-demand, no acumula estado en memoria.

### ¿Qué muestra?

Para cada bucket de precio dentro de la ventana operativa, el **cambio NETO** acumulado:

- **Verde (`added`)** → ganó liquidez: `qty(final) − qty(inicial) > 0`.
- **Rojo (`subtracted`)** → perdió liquidez: net negativo, mostrado como valor absoluto.
- **Sin fila** → bucket sin movimiento direccional medible.

**Importante — no confundir con Passive Levels o con el DOM**:
- DOM = cantidad **ACTUAL** en el nivel (foto).
- Passive Levels = cuáles niveles destacan como walls AHORA.
- OB Changes = **DELTA NETO** sobre la ventana (derivada en tiempo).

Un nivel con DOM=242 BTC y OB Change=−249 es **consistente y correcto**: perdió 249 BTC netos en el período, pero todavía quedan 242 BTC. El número negativo NO significa "vacío de liquidez".

### Algoritmo

**1. Cargar snapshots de la ventana**

```sql
SELECT s.id, s.timestamp, s.price, l.price_level, l.bid_qty, l.ask_qty
FROM depth_snapshots s JOIN depth_levels l ON l.snapshot_id = s.id
WHERE s.timestamp >= ? AND l.price_level BETWEEN ? AND ?
ORDER BY s.timestamp ASC
```

Los niveles raw se bucketean a `round(price / bucket_size) * bucket_size`. Buckets soportados: `$100` (default), `$250`.

La ventana de precio escala con el TF:

| TF  | Ventana en segundos | Ventana de precio (cada lado) |
|-----|---------------------|-------------------------------|
| 1h  | 3.600               | ±1,5%                         |
| 4h  | 14.400              | ±3%                           |
| 12h | 43.200              | ±5%                           |
| 1D  | 86.400              | ±7%                           |

**2. Detección de dual-recorder (timestamp collision)**

Si dos snapshots están separados por < 20 segundos (`DUPLICATE_TS_WINDOW_S`), es señal inequívoca de dos recorders concurrentes escribiendo a la misma DB. El intervalo nominal es 30s; un recorder solo no graba tan rápido. Se mantiene el snapshot cuyo `price` está más cerca de `current_price` y se descarta el otro.

Ver [`DEPTH_AND_SUPERVISOR.md`](DEPTH_AND_SUPERVISOR.md) → sección **Detección y eliminación de orphan uvicorns** para el fix upstream del bug que esto cubre defensivamente.

**3. Segmentación por gaps temporales**

Si dos snapshots consecutivos están separados por > 120 segundos (`MAX_GAP_S`), el recorder se pausó/reinició. El algoritmo segmenta y **usa SOLO el segmento continuo más reciente**. Comparar qty atravesando un gap es inválido — el precio probablemente se movió mucho.

`has_gaps=True` y `effective_window_seconds` reportan al frontend qué tan recortada quedó la ventana respecto a la solicitada.

**4. Net change por bucket**

Para cada bucket en el segmento efectivo:
- Se registran solo los snapshots donde **efectivamente aparece** (no se asume `qty=0` cuando el DOMProcessor deja de publicarlo — eso causaría subtractions fantasma).
- Si aparece en menos de `MIN_APPEARANCES = 2` snapshots, se descarta.
- Net = `qty(última aparición) − qty(primera aparición)`:
  - Bucket ≥ current_price → lado ASK, usar `ask_qty`.
  - Bucket < current_price → lado BID, usar `bid_qty`.

**5. Top-N adaptativo**

Rankeo por `|net|`, devuelve **top 25 por lado**. Filtro adaptativo a la volatilidad: no hay umbral absoluto en BTC, se ajusta solo al régimen.

### Endpoint REST

**`GET /api/dom/orderbook-changes`**

| Param    | Tipo | Valores | Default |
|----------|------|---------|---------|
| `window` | str  | `1h` \| `4h` \| `12h` \| `1D` | `1h` |
| `bucket` | int  | `100` \| `250` | `100` |

**Respuesta**:

```json
{
  "window": "1h",
  "bucket_size": 100,
  "window_pct": 1.5,
  "snapshot_count": 118,
  "total_snapshots_in_window": 120,
  "effective_window_seconds": 3540,
  "has_gaps": false,
  "current_price": 96500.0,
  "ts": 1778537782000,
  "asks": [{ "price": 96700.0, "added": 12.3, "subtracted": 0.0 }],
  "bids": [{ "price": 96200.0, "added": 0.0,  "subtracted": 8.4 }]
}
```

Cada fila tiene un solo lado poblado (`added > 0 && subtracted == 0` o viceversa).

**Cache**: TTL 30s por `(window, bucket)`. En cada cache hit, `current_price` y `ts` se **refrescan al valor live** (overlay). El cómputo pesado (asks/bids/metadata) sigue cacheado.

**Validaciones**: `window` o `bucket` inválido → HTTP 400. `DepthRecorder` no inicializado → 200 con payload vacío.

### Frontend

- Componente: [`OrderBookChangesTable.tsx`](../frontend/src/components/OrderBookChangesTable.tsx).
- **Window** persistido en `rtbflow_orderbook_changes_window`.
- **Bucket** persistido en `rtbflow_orderbook_changes_bucket`.
- Polling cada 30s (alineado con cache backend). Cambiar window o bucket dispara fetch inmediato.
- **Auto-center**: primera vez con datos (o cambio de window/bucket), scroll automático al precio actual. Polling NO reposiciona — respeta dónde estés mirando.

### Warning banner

Cuando `has_gaps=true` Y `effective_window_seconds < 80%` de la solicitada:

```
⚠ 12h solicitado · 9m efectivo (gaps detectados)
```

Indica que la ventana solicitada no está completa por interrupciones en la grabación. La tabla muestra el segmento continuo más reciente.

### Constantes clave

Definidas en [`backend/api/orderbook_changes.py`](../backend/api/orderbook_changes.py):

| Constante | Valor | Significado |
|-----------|-------|-------------|
| `WINDOW_CONFIG` | dict | TF → (segundos, window_pct) |
| `VALID_BUCKETS` | `(100, 250)` | Tamaños de bucket |
| `TOP_N_PER_SIDE` | `25` | Top buckets por lado |
| `MIN_APPEARANCES` | `2` | Mínimo de snapshots donde aparece un bucket |
| `MAX_GAP_S` | `120` | Gap > esto → segmento nuevo |
| `DUPLICATE_TS_WINDOW_S` | `20` | Colisión < esto → dual-recorder |
| `CACHE_TTL_S` | `30.0` | TTL del cache en memoria |

### Por qué OB Changes NO es un indicador del Registry

Es bidimensional (precio × added/subtracted) y no se reduce bien a una key del `IndicatorRegistry`. Es **herramienta visual/discrecional**, como el DOM Footprint. Si en el futuro se quisieran derivar señales algorítmicas, se podrían publicar agregados (e.g. `book_added_bid_within_1pct`) — pero por ahora no se hace.

### Limitaciones

- **Depende de `depth_history.db`**. Si el recorder está pausado o sin historial, la tabla está vacía.
- **Solo funciona en live**. No se ejecuta en backtests.
- **Ventana efectiva limitada por continuidad**. Si el supervisor reinició recientemente o hubo gaps, las ventanas largas se ven recortadas al segmento más reciente continuo. Es comportamiento intencional para evitar artefactos.
- **Net change no captura volatilidad intra-ventana**. Un bucket que rotó liquidez agresivamente pero terminó igual queda en net ≈ 0 (descartado). Por diseño — net change mide dirección, no actividad bruta.
- **El cache de 30s implica lag de hasta 30s en las filas asks/bids** (cómputo pesado). El `current_price` y `ts` sí se refrescan live.

> **Nota OB Depth (panel de liquidez de TradingPage):** las bandas 1/2/5/10% se calculan desde el mismo libro live mantenido por diffs WS, en una pasada por lado. No se usa el snapshot REST `limit=1000` (se truncaba en ~0.25-0.30%). Una banda se publica solo si se cumplen AMBAS: (a) **time-gate** desde el último seed/swap — 1%/2%: 5 min, 5%: 30 min, 10%: 60 min — en event-time del exchange, y (b) reach (≥2 niveles más allá del borde en cada lado). El reseed real del 2026-12-23 mostró ratio live/Binance ~0.48-0.65 a los 0.2 min pese a niveles lejanos; de ahí el time-gate. Si no hay cobertura, los valores son `null`, la presión es `null` y la UI muestra `—` con tooltip "libro incompleto, se está rellenando". Si el libro queda inválido (gap/transporte perdido), el scheduler limpia las 17 keys a `None` en su ciclo y no republica snapshots viejos hasta un nuevo seed con age y reach. **Binance solo publica referencias de profundidad hasta 5%**: el 10% es una lectura del libro live con time-gate conservador de 60 min, no una banda de referencia oficial.

---

## Checklist de validación visual

1. **Arrancar supervisor** (`python scripts/supervisor.py start`).
2. **Abrir** `http://localhost:5173` y dirigirse al panel inferior de la columna 3.
3. **Tab switcher**: clic en `PASSIVE LEVELS` ↔ `OB CHANGES` — debe alternar sin recargar.
4. **Passive Levels — presets**: TIGHT/MEDIUM/WIDE deben refrescar tabla con distintas ventanas. Verificar persistencia en `localStorage`.
5. **OB Changes — windows**: 1h/4h/12h/1D deben refrescar con distintos rangos. Verificar persistencia.
6. **Botón ⊕**: en ambas tablas debe centrar el scroll en la fila del precio actual.
7. **WS stale**: parar el backend → tablas conservan datos con opacity 0,55 + label "Reconectando…".
8. **Recovery**: reiniciar backend → opacity vuelve a 1.0 y label desaparece.
9. **OB Changes warning**: tras un restart reciente del supervisor, el banner amarillo debe aparecer en ventanas largas (12h, 1D) indicando "X efectivo (gaps detectados)".
10. **Color coding Passive Levels**: con mercado activo, verificar bandas amber/naranja/rojo según z-score.

---

## Cambios destacados en la implementación (resumen histórico)

**Passive Levels**:
- v5 — z-score por bandas de distancia (no global, evita aplastamiento de walls profundos).
- v6 — outer-pool fallback para bandas esparsas en WIDE.
- v2 (tracked walls) — anti-flicker, persistencia tras caída temporal del z-score.
- v4 — peak decay tras 4h, columna Peak Age, tooltips educativos.

**OB Changes**:
- v1 — sum-of-deltas bidireccional (mostraba added y subtracted simultáneo, ruido del market making).
- v2 — net change semántico (cada fila un solo lado, replica Bookmap).
- v3 — gap trimming temporal (usa solo segmento continuo más reciente).
- v4 — dual-recorder detection por timestamp collision + cache overlay de current_price.

---

## Liquidity Heatmap (tab)

> Tercer tab del panel DOM: heatmap precio×tiempo de liquidez resting (estilo Bookmap/Elenchev).
> Aditivo, frontend-first, sin impacto en signal engine ni fidelidad de backtest (consolidado desde
> el antiguo `DOM_LIQUIDITY_HEATMAP_DESIGN.md`).

### Fuente de datos (decisión)

Ningún endpoint REST devuelve una matriz depth precio×tiempo, así que el heatmap arma un **ring buffer
client-side** desde el feed WS `dom_update` que ya se consume vía `useStore.s.dom`
(`{bids:[[p,q]], asks:[[p,q]]}`) + `s.price.last`. Cold-start: estado vacío ("Accumulating liquidity…")
hasta que el buffer se llena. Sin editar el WS handler: el heatmap se suscribe a `s.dom` vía
`useStore.subscribe`.

### Componentes

1. `frontend/src/hooks/useDepthHistory.ts` — se suscribe a `s.dom` + `s.price.last`; sampling throttled
   (≤ 1 columna por `sampleIntervalMs`, default 1000ms); por sample bucketea bids/asks por `bucketSize`
   ($100/$250) en `Map<priceBucket,{bid,ask}>`; ring buffer acotado de `maxCols` (más viejo se descarta),
   guardado en un ref (re-render como mucho cada `sampleIntervalMs`). Devuelve
   `{ columns, priceMin, priceMax, maxQty }`.
2. `frontend/src/components/LiquidityHeatmap.tsx` — **primer componente canvas del repo.** Canvas 2D,
   DPR-scaled, `ResizeObserver`. Filas = buckets de precio (auto-centrado en precio actual), columnas =
   tiempo (más nuevo a la derecha). Intensidad = qty resting; bids `--color-dom-bid #3b82f6`, asks
   `--color-dom-ask #f43f5e`. Toggle de escala log (default)/linear. Eje de precio a la izquierda (formato
   europeo), línea de precio actual. Controles: window (→ maxCols), bucket size, escala. Prefs en
   `localStorage` (`rtbflow_liquidity_heatmap_*`, patrón `OrderBookChangesTable`). Stale: dim cuando
   `!connected`; estado vacío mientras se llena el buffer.
3. `frontend/src/components/DomPanel.tsx` — agrega el tab `{key:'heatmap',label:'LIQUIDITY'}` + render.

### Backfill histórico L2 (v2)

El heatmap backfillea liquidez histórica reconstruyendo el book L2 desde la data raw grabada — aditivo,
read-only, sin impacto en signal-engine/backtest:

- **Reconstructor** `backend/recorder/depth_l2_reconstructor.py`: lee el parquet del `DepthL2RawRecorder`
  con **dual-read por día** — el archivo plano legacy `{diff,checkpoint}/YYYY-MM-DD.parquet` (si existe)
  MÁS todos los shards del layout per-flush `{diff,checkpoint}/YYYY-MM-DD/{first_ts}-{last_ts}.{ns}.parquet`
  (poda shards por el rango del nombre sin abrir footers; ambos layouts se mergean sin flag — caso deploy-day
  incluido). Ordena en memoria (diffs por `(ts,u,U,pu)`, checkpoints por `(ts,last_u)`) y **dedupea en
  lectura** (duplicados cross-flush de un requeue tras write parcial fallido son idempotentes para el book
  pero dispararían `gap` en falso). Siembra desde el último checkpoint ≤ target,
  aplica los diffs @depth de Binance subsiguientes (qty==0 → remove) con guard anti-double-count
  `u > last_u`, y detecta gaps de secuencia (`pu != prev.u`, incluida la frontera checkpoint→primer-diff).
  Puro y determinístico; validado por un fidelity oracle checkpoint-a-checkpoint (reconstruir desde CP_n +
  diffs debe igualar un CP_{n+1} capturado independientemente). Si el mismo root contiene reportes de
  conversión `depth_l2_raw/reports/YYYY-MM-DD/_done.json`, el reconstructor también usa sus `gaps`.
  Dentro de un gap declarado no devuelve niveles; después del corte exige un checkpoint nuevo. Los
  extremos de un gap finito están abiertos (el último evento válido y el checkpoint de reinicio quedan
  utilizables). Los gaps superpuestos y los que cruzan medianoche no exponen un checkpoint de carry
  intermedio. Un inicio frío sin semilla se muestra vacío, sin `gap`, fuera de los intervalos declarados.
  Las grabaciones nativas sin reportes conservan su comportamiento.
- **Endpoint** `GET /api/dom/depth-history?window=&bucket=&end=`: read-only, thread-offloaded, devuelve un
  grid precio×tiempo. Un gap declarado produce `{mid:null,buckets:{},gap:true}` (con el timestamp de la
  columna), incluso en una ventana histórica sin checkpoint en lookback. Sin columnas renderizables
  devuelve `{available:false, columns:[]}`. En Live, si un reporte presente es inválido, registra la
  advertencia y devuelve la misma respuesta vacía. Las lecturas Parquet acotadas (pyarrow predicate pushdown
  + `CHECKPOINT_LOOKBACK_MS`) limitan memoria y descartan seeds stale.
- **Frontend Live:** `LiquidityHeatmap` fetchea el endpoint una vez por bucket size en mount y siembra el
  buffer singleton (prepend cronológico), luego sigue con append live.

### Fuente separada: Histórico CryptoHFTData

- **Live** es el valor por defecto. **Histórico CryptoHFTData** permite elegir el fin de ventana en UTC,
  del **17/06/2026** al **13/12/2026** inclusive. La ventana, el bucket y la escala se ajustan sin modificar
  los controles ni el buffer de Live. El gráfico histórico sólo muestra datos de su consulta; no usa
  muestras ni trades agresivos del WebSocket. Volver a Live recupera su buffer habitual.
- El histórico es de sólo lectura y lleva siempre el distintivo **CryptoHFTData · fidelidad no certificada**.
  Es una vista de investigación, no evidencia de fidelidad ni de promoción. Las columnas con gaps declarados
  no muestran liquidez y llevan un tick ámbar; el libro no se vuelve a mostrar hasta un reseed válido.
- La consulta histórica añade `provider=cryptohftdata` y exige un `end` explícito en ms epoch dentro del rango.
  La respuesta identifica `provider: "cryptohftdata"` y `fidelity: "uncertified"`. Si falta o es inválido un
  reporte requerido, responde HTTP 503 con `detail.error: "historical_depth_unavailable"`, sin fallback a Live.
  Un `end` histórico ausente o fuera del rango responde HTTP 400, igual que un proveedor desconocido o un
  parámetro `provider` repetido. Una consulta con `provider` repetido se rechaza sin resolver ningún origen.
  `provider=live` añade `provider: "live"` y `fidelity: "native"`; omitir `provider` conserva el payload anterior.
  La selección sólo afecta a este GET: la grabación y la purga siguen usando exclusivamente su root live.

### Limitaciones conocidas

- **Cola frozen ≤10-min — RESUELTO (clamp implementado).** El endpoint solo lee parquet *flusheado*; el
  recorder bufferea hasta su flush interval en memoria. Antes, las columnas entre el último flush en disco y
  `end=now` renderizaban el último book conocido congelado (`gap:false`) hasta que las columnas WS live tomaban
  el relevo. El fast-follow ("clampear la historia servida al último dato real en disco") **ya está buildeado**:
  el reconstructor expone `last_data_ts` (`backend/recorder/depth_l2_reconstructor.py`) y el endpoint recorta el
  grid con `clamp_to_last_data` — activo **solo en queries live** (`end is None`); las ventanas históricas con
  `end` explícito no se recortan (`backend/api/routes.py`, `_reconstruct_depth_history_grid`). El frontend
  simplemente nunca recibe las columnas frozen recortadas.
- **Sin data real todavía.** El raw L2 recorder recién se mergeó; hasta que acumule data el endpoint devuelve
  `available:false` y el heatmap se comporta live-only.
- **Window seed-once.** Abrir en 2m y luego cambiar a 20m backfillea solo lo fetcheado para la primera window;
  el span extra se llena en vivo hacia adelante (deliberado).
- **Columnas event-time, no wall-clock (v1).** Las columnas se agregan cuando se toma un sample de
  `dom_update`, no en un eje temporal uniforme; durante un gap de reconexión WS no se agregan columnas, así
  que el gap renderiza como columnas temporalmente adyacentes en vez de un hueco visible.
- **Sampling 1s aliasea flicker sub-segundo.** Spoofing/pulling que aparece y desaparece dentro de un sample
  es invisible al heatmap por diseño.
- **Normalización global de `maxQty`.** La intensidad se normaliza contra el mayor qty resting visible; una
  mega-wall puede aplastar el contraste del resto. La escala log (default) mitiga, no elimina.
- **El buffer persiste toda la vida de la app** (ring buffer en singleton module-level): sobrevive a switches
  de tab y cambios de control; solo se resetea en re-agregación genuina (cambio de bucket size) o reload — sin
  affordance explícito de "clear history" en v1.

### Non-goals

Cualquier cambio Nautilus/backtest. (El overlay de deltas de trades agresivos ya no es un non-goal: `LiquidityHeatmap.tsx` tiene un toggle `showTrades` que lo implementa.)
