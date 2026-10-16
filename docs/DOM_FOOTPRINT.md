# DOM Footprint — Documentación Técnica

## Overview

El DOM Footprint es una visualización híbrida del Depth of Market que combina:
1. **Órdenes pasivas** (BIDS/ASKS) — liquidez en el libro
2. **Trades agresivos** (BUYS/SELLS) — actividad de takers
3. **Volumen agresivo** (VOL) — suma de buys + sells

## Arquitectura

### Backend

**Archivo:** `backend/engine/dom.py`

```python
class DOMProcessor:
    """Mantiene libro de órdenes + footprint de trades agresivos."""

    DOM_BASE_GROUP = 10       # Buckets de $10
    DOM_RANGE_USD = 10_000    # Rango ±$10k del precio actual

    def process_trade(self, trade: dict) -> None:
        # Acumula trades agresivos por bucket de precio
        bucket = floor(price / 10) * 10
        if is_buyer_maker:
            sells[bucket] += qty  # Taker vendiendo
        else:
            buys[bucket] += qty   # Taker comprando
```

**Flujo de datos:**
1. WebSocket `@aggTrade` → `process_trade()` acumula en footprint
2. WebSocket `@depth@100ms` → actualiza libro de órdenes
3. Cada 500ms → `get_raw_levels()` genera snapshot con footprint
4. Snapshot enviado al frontend vía WebSocket `dom_update`

### REST sin dashboard

`GET /api/dom` ya no depende de `last_snapshot` ni de clientes WebSocket.
Conserva el payload agrupado (buckets de $10, rango ±$10k, footprint,
totales redondeados, ratio, `group_base`, `footprint_start`, `timestamp`).
`timestamp` sigue siendo el timestamp del evento depth de Binance en ms,
no la hora de la petición ni del worker.

La petición copia libro, footprint, precio, timestamp y validez juntos en el
thread del event loop, sin `await`; la agrupación pura corre sobre esas copias
en un worker. Por instancia hay una sola tarea compartida y un cache de 500ms
(desde la captura, cadencia visual existente). Las peticiones concurrentes
comparten el trabajo; cancelar una petición no cancela la tarea compartida.
La copia cuesta O(n) en el loop, solamente al renovar el cache bajo demanda;
no se agregan locks ni agrupación al feed sin consumidores.

Libro no inicializado, inválido, sin precio, sin ambos lados agrupados, con
timestamp ausente/futuro/no finito o de más de 15s devuelve HTTP 503, no un
libro aparentemente válido con liquidez cero. El umbral reutiliza
`DEPTH_FRESHNESS_MAX_AGE` de `backend/runtime_limits.py`; tolera cortes breves,
NO garantiza tiempo real. Cada respuesta comprueba validez y edad, incluso
si viene del cache. Una sustitución REST del libro borra el timestamp antiguo:
hasta el próximo diff con timestamp válido no hay medición publicable.
Una invalidación o sustitución descarta la generación anterior del cache.
Los diffs ordinarios pueden avanzar mientras se agrupa: la respuesta conserva
el contenido y timestamp de la captura, nunca se reetiqueta como más reciente.

Alcance: solo lectura REST y extracción compartida de agrupación; el gating de
broadcast UI, ingestión, indicadores, recorders y supervisor no cambian. La
posible carrera preexistente del snapshot UI en worker no se corrige aquí.
La verificación independiente local pasó 79 pruebas sintéticas, incluida la
respuesta HTTP en memoria, sin arrancar servicios. Quedan pendientes despliegue
y medición de rendimiento en runtime; no se certificó la versión del VPS.

### Frontend

**Archivo:** `frontend/src/components/DomTable.tsx`

**Columnas (7 total):**

| Col | Ancho | Dato | Visual |
|-----|-------|------|--------|
| BIDS | 60px | bid_qty | Barra azul (ancho proporcional) |
| BUYS | 48px | footprint.buys | Fondo verde (intensidad) |
| PRICE | 100px | price | Texto centrado |
| SELLS | 48px | footprint.sells | Fondo rojo (intensidad) |
| ASKS | 60px | ask_qty | Barra roja (ancho proporcional) |
| DELTA | 55px | buys - sells | Color según signo |
| VOL | 75px | buys + sells | **Barra gris + número** |

**Funciones de renderizado:**

```javascript
// Barras proporcionales (BIDS/ASKS/VOL)
const pct = (qty / maxQty) * 100
<div style={{ width: `${pct}%`, backgroundColor: 'rgba(...)' }} />

// Heatmap (BUYS/SELLS)
const intensity = Math.min(value / maxValue, 1) * 0.3
<div style={{ backgroundColor: `rgba(34, 197, 94, ${intensity})` }} />
```

## Layout del Dashboard

**Archivo:** `frontend/src/pages/TradingPage.tsx`

El dashboard usa un layout de **5 columnas** (ver `docs/FRONTEND_STYLE_GUIDE.md` §10.5). El DOM Footprint (`DomTable`) vive en la columna 2.

| Columna | Componente | Ancho aprox. |
|---------|------------|--------------|
| 1 | AggressiveOrders (Órdenes Agresivas) | 340px fijo |
| 2 | DomTable + OB Depth | 380-440px |
| 3 | Live Footprint | 320-420px |
| 4 | Histórico de Señales + Volume Analysis + Trade Activity | 480-540px |
| 5 | Indicadores | flex (resto del espacio) |

En **modo dockable** (Fase 2.1) el usuario puede arrastrar, reordenar y redimensionar cualquier panel entre las 5 columnas; los anchos/orden de arriba son el DEFAULT (modo `fixed`), no una restricción fija.

## Agrupación de Precios

El frontend permite re-agrupar los niveles del DOM:

- **Backend:** Siempre agrupa en buckets de $10 (`DOM_BASE_GROUP`)
- **Frontend:** Puede re-agrupar a $10, $25, $50, $100, $250, $500, $1K
- **Default:** $10 (coincide con backend para máxima precisión)

La función `groupRawLevels()` en `DomTable.tsx` maneja el re-agrupamiento:

```javascript
function groupRawLevels(rawBids, rawAsks, footprint, groupSize, currentPrice) {
    // Agrupa bids, asks y footprint en buckets del tamaño seleccionado
    // Calcula buys, sells, delta y volume por bucket
}
```

## Colores y Estética

**Paleta de colores:**

| Elemento | Color | Hex |
|----------|-------|-----|
| BIDS (pasivo) | Azul | `#3b82f6` / `#22c55e` en barra |
| BUYS (agresivo) | Verde brillante | `#4ade80` |
| ASKS (pasivo) | Rojo | `#f43f5e` / `#ef4444` en barra |
| SELLS (agresivo) | Rojo brillante | `#f87171` |
| VOL | Gris | `#9ca3af` |
| Fondo barra VOL | Gris semi-transparente | `rgba(148, 163, 184, 0.35)` |
| PRICE | Gris neutro | `#475569` |
| Header | Gris oscuro | `#334155` |
| Fondo DOM | Casi negro | `#0d1117` |

## Threshold de Órdenes Agresivas

**Archivo:** `frontend/src/components/AggressiveOrders.tsx`

Opciones de filtrado disponibles (5 thresholds):
- `≥0.01` BTC — Default, whales pequeños
- `≥0.05` BTC — Trades medianos
- `≥0.1` BTC — Whales (resaltado en amarillo)
- `≥0.5` BTC — Whales grandes
- `≥1.0` BTC — Mega whales

El filtrado es **client-side** — el backend envía todas las órdenes ≥0.001 BTC y el frontend filtra según el threshold seleccionado.

## WebSocket Messages

**Tipo:** `dom_update`

```json
{
  "type": "dom_update",
  "data": {
    "bids": [[67930, 12.5], [67920, 8.3], ...],
    "asks": [[67940, 15.2], [67950, 9.1], ...],
    "footprint": {
      "67930": [1.5, 0.8],   // [buys, sells] en BTC
      "67940": [0.3, 2.1],
      "67950": [0.0, 1.2]
    },
    "bid_total": 125.5,
    "ask_total": 98.3,
    "ratio": 1.28,
    "group_base": 10
  }
}
```

**Frecuencia:** Throttled a 500ms (2 actualizaciones por segundo máximo)

## Performance Considerations

1. **Throttling:** El DOM se envía máximo cada 500ms para no saturar el WebSocket. Además, el frontend throttlea el render a 750ms (`DomTable.tsx` — `DOM_RENDER_THROTTLE_MS = 750`).
2. **Agrupación:** Re-agrupar en el frontend es O(n) donde n = niveles visibles (~40)
3. **Memoization:** `useMemo` en `groupRawLevels` evita recalcular si no cambian los datos
4. **Max levels:** Limitado a 40 niveles por lado (ask/bid) para evitar renderizado excesivo

## Debugging

Logs útiles del backend:

```python
# Verificar que trades llegan al footprint
logger.debug("Footprint accum: buckets=%d, total_buys=%.4f, total_sells=%.4f")

# Verificar contenido del snapshot
logger.debug("DOM broadcast: footprint entries=%d, fp_buys=%.4f, fp_sells=%.4f")
```

## Troubleshooting

**Problema:** Columnas BUYS/SELLS/DELTA aparecen vacías
**Causa:** El frontend agrupaba en $50 mientras el backend usa $10
**Solución:** Cambiar `DEFAULT_GROUP = 10` en `DomTable.tsx`

**Problema:** VOL cortado o no se leen los números
**Causa:** Ancho de columna insuficiente
**Solución:** Aumentar grid column width (actual: 75px)

**Problema:** Órdenes Agresivas no caben en pantalla
**Causa:** Ancho de 260px insuficiente para la columna TIPO
**Solución:** Aumentar a 300px en `TradingPage.tsx`

## Archivos Relacionados

- `backend/engine/dom.py` — Acumulación de footprint
- `backend/main.py` — Integración con WebSocket server
- `frontend/src/components/DomTable.tsx` — Componente DOM
- `frontend/src/components/AggressiveOrders.tsx` — Tabla de órdenes
- `frontend/src/pages/TradingPage.tsx` — Layout del dashboard
- `frontend/src/hooks/useWebSocket.ts` — Manejo de mensajes WS
