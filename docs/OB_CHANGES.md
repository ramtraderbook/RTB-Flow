# Order Book Changes (OB Changes)

Tabla de **flujo neto** del orderbook por nivel de precio, en ventanas configurables (1h, 4h, 12h, 1D). Es una herramienta de lectura discrecional, complementaria a `Passive Levels`. Vive como segunda pestaña dentro del mismo panel UI.

> Si vas a tocar este feature, mirá también [`PASSIVE_LEVELS.md`](PASSIVE_LEVELS.md) (para el panel compartido) y [`DEPTH_AND_SUPERVISOR.md`](DEPTH_AND_SUPERVISOR.md) (para entender el origen de los snapshots).

---

## ¿Qué muestra la tabla?

Para cada bucket de precio dentro de la ventana operativa actual, el **cambio NETO** acumulado:

- **Verde (`added`)** → el nivel ganó liquidez en el período: `qty(final) − qty(inicial) > 0`.
- **Rojo (`subtracted`)** → el nivel perdió liquidez en el período: el net change es negativo, se muestra como valor absoluto.
- **Sin fila** → el bucket no tuvo movimiento direccional medible.

**Importante**: no confundir con DOM. El DOM muestra qty **actual**. OB Changes muestra el **delta neto** sobre la ventana. Un nivel con DOM=242 BTC y OB Change=−249 es totalmente consistente: significa que ese nivel perdió 249 BTC netamente en el período, pero todavía quedan 242 BTC ahí. El número negativo NO significa "vacío".

---

## Diferencia conceptual con Passive Levels

| | Passive Levels | OB Changes |
|---|---|---|
| Mide | Estado ACTUAL (foto del libro) | FLUJO acumulado (derivada en ventana) |
| Algoritmo | z-score MAD por banda | net change per-bucket |
| Datos | DOM en vivo (in-memory tracker) | Snapshots históricos (`depth_history.db`) |
| Frecuencia | 1Hz (WS push) | On-demand REST con cache 30s |

Son complementarios — Passive Levels te dice *dónde están las paredes ahora*; OB Changes te dice *cómo se construyeron* en las últimas N horas.

---

## Algoritmo

### 1. Cargar snapshots de la ventana

Query a `depth_history.db`:
```sql
SELECT s.id, s.timestamp, s.price, l.price_level, l.bid_qty, l.ask_qty
FROM depth_snapshots s JOIN depth_levels l ON l.snapshot_id = s.id
WHERE s.timestamp >= ? AND l.price_level BETWEEN ? AND ?
ORDER BY s.timestamp ASC
```

La ventana de precio (`low`, `high`) escala con el TF:

| TF  | Ventana en segundos | Ventana de precio (cada lado) |
|-----|---------------------|-------------------------------|
| 1h  | 3.600               | ±1,5%                         |
| 4h  | 14.400              | ±3%                           |
| 12h | 43.200              | ±5%                           |
| 1D  | 86.400              | ±7%                           |

Los niveles raw se bucketean a `round(price / bucket_size) * bucket_size`. Buckets soportados: `$100` (default), `$250`.

### 2. Detección de dual-recorder (timestamp collision)

Si dos snapshots están separados por **menos de 20 segundos** (`DUPLICATE_TS_WINDOW_S`), es señal inequívoca de dos recorders concurrentes escribiendo a la misma DB (el intervalo nominal es 30s; un único recorder no graba tan rápido). Se mantiene el snapshot cuyo `price` está más cerca de `current_price` (feed real) y se descarta el otro.

Sin este filtro, una sesión con dual-recorder mezclaría snapshots con feeds distintos y produciría net change artificial. Ver [`DEPTH_AND_SUPERVISOR.md`](DEPTH_AND_SUPERVISOR.md) sobre el bug upstream que esto cubre defensivamente.

### 3. Segmentación por gaps temporales

Si dos snapshots consecutivos están separados por **más de 120 segundos** (`MAX_GAP_S`), eso indica que el recorder se pausó o reinició. El algoritmo segmenta la corrida y **usa SOLO el segmento más reciente** para el cómputo. Comparar qty atravesando un gap es inválido — el precio probablemente se movió mucho en el medio y los buckets ya no representan la misma cosa.

`has_gaps=True` y `effective_window_seconds` en el payload reportan al frontend qué tan recortada quedó la ventana respecto a la solicitada.

### 4. Net change por bucket

Para cada bucket dentro del segmento efectivo:
- Se registran solo los snapshots donde el bucket **efectivamente aparece** (no se asume `qty=0` para snapshots donde no se publicó — eso causaría subtractions fantasma cuando el `DOMProcessor` cambia su rango de publicación).
- Si aparece en menos de `MIN_APPEARANCES = 2` snapshots, se descarta (sin datos confiables).
- Net = `qty(última aparición) − qty(primera aparición)`, evaluado en el lado del libro correspondiente a la posición vs `current_price`:
  - Bucket >= current_price → lado ASK, usar `ask_qty`.
  - Bucket < current_price → lado BID, usar `bid_qty`.

### 5. Top-N adaptativo

Se rankean los buckets por `|net|` y se devuelven los **top 25 por lado**. Este filtro es adaptativo: en mercados volátiles los magnitudes son grandes y top-25 captura lo relevante; en mercados estables los magnitudes son chicos pero igual top-25 muestra los más activos. No hay umbral absoluto en BTC.

---

## Endpoint REST

### `GET /api/dom/orderbook-changes`

**Query params**:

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
  "asks": [
    { "price": 96700.0, "added": 12.3, "subtracted": 0.0 }
  ],
  "bids": [
    { "price": 96200.0, "added": 0.0,  "subtracted": 8.4 }
  ]
}
```

Cada fila tiene **un solo lado** poblado (`added > 0 && subtracted == 0` o viceversa). El otro es 0 por construcción.

### Cache

- Llave: `(window, bucket)`. TTL: 30s. 8 combinaciones máximas → cache trivial en memoria del backend.
- En cada cache hit, `current_price` y `ts` se **refrescan al valor live** (overlay). El cómputo pesado (asks/bids/metadata) sigue cacheado.

### Validaciones

- `window` inválido → HTTP 400.
- `bucket` inválido → HTTP 400.
- `DepthRecorder` no inicializado o `last_price <= 0` → 200 con payload vacío (`asks: []`, `bids: []`) para que el frontend muestre estado "sin datos" sin romper.

---

## Frontend

### Componente y ubicación

- **Wrapper**: [`frontend/src/components/DomPanel.jsx`](../frontend/src/components/DomPanel.jsx). Tab switcher LEVELS / OB CHANGES en el header del panel.
- **Tabla**: [`frontend/src/components/OrderBookChangesTable.jsx`](../frontend/src/components/OrderBookChangesTable.jsx). 

Se monta en la columna 3 de la TradingPage (panel inferior de 34% de altura), reemplazando al `PassiveLevelsTable` directo. La tab elegida se persiste en `localStorage` bajo `rtbflow_dom_panel_tab`.

### Controles

- **Window**: 1h / 4h / 12h / 1D. Persistido en `localStorage` (`rtbflow_orderbook_changes_window`).
- **Bucket**: $100 / $250. Persistido (`rtbflow_orderbook_changes_bucket`).
- **Botón ⊕**: centra el scroll de la tabla en la fila del precio actual.

### Polling

El componente hace fetch cada 30s (alineado con el cache backend). Cambiar window o bucket dispara fetch inmediato.

### Warning banner

Cuando el backend devuelve `has_gaps=true` Y `effective_window_seconds < 80%` de la solicitada, aparece una franja amarilla en el header:

```
⚠ 12h solicitado · 9m efectivo (gaps detectados)
```

Esto indica que la ventana solicitada no está completa por interrupciones en la grabación del recorder. La tabla muestra el segmento continuo más reciente, no la ventana solicitada completa.

### Auto-center

La primera vez que la tabla recibe datos (o cuando cambian window/bucket), hace auto-scroll a la fila del precio actual. El polling de 30s no reposiciona — respeta dónde estés mirando.

---

## Constantes clave

Definidas en [`backend/api/orderbook_changes.py`](../backend/api/orderbook_changes.py):

| Constante | Valor | Significado |
|-----------|-------|-------------|
| `WINDOW_CONFIG` | dict | TF → (segundos, window_pct cada lado) |
| `VALID_BUCKETS` | `(100, 250)` | Tamaños de bucket aceptados |
| `TOP_N_PER_SIDE` | `25` | Top buckets por lado |
| `MIN_APPEARANCES` | `2` | Mínimo de snapshots donde aparece un bucket |
| `MAX_GAP_S` | `120` | Gap > esto → segmento nuevo |
| `DUPLICATE_TS_WINDOW_S` | `20` | Colisión < esto → dual-recorder |
| `CACHE_TTL_S` | `30.0` | TTL del cache en memoria |

---

## Por qué OB Changes no es un indicador del Registry

OB Changes es bidimensional (precio × added/subtracted) y no se reduce bien a una key del `IndicatorRegistry`. Es **herramienta visual/discrecional**, como el DOM Footprint. Si en el futuro se quisiera derivar señales algorítmicas, se podrían publicar agregados como `book_added_bid_within_1pct` o `book_subtracted_ask_within_1pct` — pero por ahora no se hace para no inflar el Registry sin uso operativo claro.

---

## Limitaciones conocidas

- **Depende de `depth_history.db`**. Si el `DepthRecorder` 30s/SQLite está pausado o sin historial, la tabla está vacía.
- **Solo funciona en live**. No se ejecuta en backtests (el backtester no escribe a `depth_history.db`).
- **Ventana efectiva limitada por continuidad**. Si el supervisor reinició recientemente o el backend tuvo gaps, las ventanas largas se ven recortadas al segmento más reciente continuo. Es comportamiento intencional para evitar artefactos — preferimos honestidad sobre cobertura.
- **Net change no captura volatilidad intra-ventana**. Un bucket que rotó liquidez agresivamente pero terminó con qty similar a la inicial aparece con net ≈ 0 (descartado). Esto es por diseño — net change mide dirección, no actividad bruta.
- **El cache de 30s implica un lag de hasta 30s en las filas asks/bids** (el cómputo pesado). El `current_price` y `ts` sí se refrescan en vivo gracias al overlay.
