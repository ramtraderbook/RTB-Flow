# ORDER FLOW SNAPSHOT

Panel compacto de lectura operativa. Combina métricas de Order Flow por timeframe con contexto global de mercado. Es **read-only** — consume indicadores, no genera señales.

**Frontend:** `frontend/src/components/FootprintLiveTable.tsx`  
**Título:** `ORDER FLOW SNAPSHOT` / subtítulo: `Footprint + contexto`

---

## Flujo de datos

```
Binance WS/REST
      │
      ▼
Nodo Nautilus/Rust (3.0/3.1) + Data (depth 3.2)
      │
      ▼
ws_server.py  →  type:"snapshot" (inicial)  +  type:"indicator_update" (ciclo 2s)
      │
      ▼
useStore.ts  →  state.indicators  +  state.oi
      │
      ▼
FootprintLiveTable.tsx
```

Data sirve las claves 3.0/3.1 desde el nodo, con contrato en `backend/indicators/data_module_keys.json` (448 general, 798 orderflow y 18 extras TRADING). Si el nodo está stale o ausente, los valores son `None`, sin fallback legacy; `indicator_source` informa el estado. TRADING muestra «Indicadores: Motor Rust» o «Indicadores sin actualizar» y atenúa los paneles de indicadores.

El componente suscribe a 8 selectores del store (nunca al slice completo `s.indicators`):

```js
const connected        = useStore((s) => s.connected)
const connectedAt      = useStore((s) => s.connectedAt)
const lastHeartbeatAt  = useStore((s) => s.lastHeartbeatAt)
const lastMarketDataAt = useStore((s) => s.lastMarketDataAt)
const oi               = useStore((s) => s.oi)  // { change_*, percentile_* }
// Los tres slices de indicadores llegan filtrados por prefijo (pickByPrefix + useShallow):
const orderflow = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, FOOTPRINT_ORDERFLOW_PREFIXES)))
const general   = useStore(useShallow((s) => pickByPrefix(s.indicators?.general   || {}, FOOTPRINT_GENERAL_PREFIXES)))
const depth     = useStore(useShallow((s) => pickByPrefix(s.indicators?.depth     || {}, FOOTPRINT_DEPTH_PREFIXES)))
```

---

## Sección A — Grid por timeframe (1H · 4H · 1D)

Columnas: `Métrica | 1H | 4H | 1D`

| Fila | Registry key | Módulo backend | Notas |
|------|-------------|----------------|-------|
| **Vol** | `general.volume_{tf}` | Módulo 3.0 — VolumeAnalyzer | Volumen total de la barra cerrada |
| **ASK** | `orderflow.footprint_live_total_buy_{tf}` | Módulo 3.1 — footprint.py | Volumen agresivo comprador acumulado en la barra |
| **BID** | `orderflow.footprint_live_total_sell_{tf}` | Módulo 3.1 — footprint.py | Volumen agresivo vendedor acumulado en la barra |
| **VPOC** | `general.vpoc_{tf}` *(canónico)* → fallback `orderflow.footprint_live_vpoc_{tf}` | Módulo 3.0 (4H/1D) / 3.1 (1H) | `VolumeProfileCalculator` no genera `vpoc_1h`, por eso 1H usa el VPOC live del footprint |
| **Delta** | `orderflow.delta_{tf}` | Módulo 3.1 — delta.py | Delta de la barra cerrada (no parcial/current) |
| **CVD** | `orderflow.cvd_{tf}` | Módulo 3.1 — cvd.py | CVD acumulado por horizonte (ver mapa en `manual/INDICATOR_MODULES_3X.md`) |
| **OI Δ** | `oi.change_1h_pct` / `oi.change_4h_pct` / `oi.change_day_pct` | Slice `oi` (REST polling 60s) | Cambio porcentual de Open Interest; fuente separada de `indicators` |

Los colores de columna se aplican con `TF_ROLE_COLORS` según el rol de cada TF:
- `1H` → rol `'Intradía-L'`
- `4H` → rol `'Contexto/IA'`
- `1D` → rol `'Macro/IA'`

---

## Sección B — Contexto global (sin TF)

Separador visual: `Contexto global / No depende de TF`

| Fila | Registry keys | Módulo backend | Notas |
|------|--------------|----------------|-------|
| **Funding** | `general.funding_rate_current`, `general.funding_direction` | Módulo 3.0 | `long_pays` / `short_pays` / `Neutral`. Verde si ≥ 0, rojo si < 0 |
| **OI Percentil** | `oi.percentile_24h`, `oi.percentile_week` | Slice `oi` | Percentil del OI actual vs ventana 24H y 7D |
| **VWAP** | `general.vwap_session/weekly/monthly` + `_position` | Módulo 3.0 — VWAP calculator | Precio + posición (`ABOVE`/`BELOW`). Verde=above, rojo=below, amarillo=at |
| **Volume Profile** | `general.vah_{1D/1W/1M}`, `general.vpoc_{1D/1W/1M}`, `general.val_{1D/1W/1M}` | Módulo 3.0 — VolumeProfileCalculator | 3 columnas: Diario / Semanal / Mensual. Cada una muestra VAH (verde), VPOC (amarillo), VAL (rojo) |
| **OrderBook** | `depth.ob_depth_pressure`, `depth.ob_depth_ratio_2pct`, `depth.ob_depth_ratio_5pct`, `depth.ob_depth_ratio_10pct` | Módulo 3.2 | Badge de presión dominante (`BID_HEAVY`/`ASK_HEAVY`/`BALANCED`). Ratio > 1 verde (BID domina), < 1 rojo (ASK domina). Si la banda no está cubierta (libro rellenándose tras reseed/reconnect) el valor es `null` y la UI muestra `—` con tooltip "libro incompleto, se está rellenando" |
| **Top Traders L/S** | `general.net_long_pct`, `general.net_short_pct`, `general.net_ls_ratio` | Módulo 3.0 — TopTraderRatio | Barra proporcional verde/rojo + ratio numérico |
| **Whale Percentiles** | `orderflow.aggressive_percentile_5m`, `orderflow.aggressive_percentile_1h` | Módulo 3.1 — aggressive.py | Dos tarjetas: ventana 5m y 1h. Cada una muestra percentil, dominante (BUY/SELL/NEUTRO) y régimen (EXTREMO/ALTO/SOBRE AVG/NORMAL/BAJO) con barra de porcentaje |

---

## Header — Badge de freshness

| Estado | Condición |
|--------|-----------|
| `LIVE` | Conectado + heartbeat ≤ 60s + feed ≤ 90s |
| `STALE FEED` | Conectado, heartbeat ok, pero `lastMarketDataAt` > 90s |
| `HEARTBEAT STALE` | Conectado pero `lastHeartbeatAt` > 60s |
| `DISCONNECTED` | WS desconectado |

Muestra también: `HB <edad>` (tiempo desde último heartbeat) y `Feed <edad>` (tiempo desde último dato de mercado).

---

## Notas de implementación

- Las claves 3.0/3.1 son calculadas por los actores del nodo y publicadas por Data en el ciclo de snapshots; los nombres de calculadores en las tablas identifican la referencia legacy, no el runtime de Data.
- `volume_{tf}` es volumen 3.0, no del footprint.
- `vpoc_1h` no existe en `VolumeProfileCalculator` (umbral mínimo de barras). El fallback a `footprint_live_vpoc_1h` es intencional.
- El slice `oi` no pertenece a `indicators`; lo alimenta el REST polling de OI (cada 60s). Sus keys son planas (`oi.change_1h_pct`, no `indicators.oi.*`).
- CVD en el grid usa la barra cerrada por TF, no `cvd_current`. Esto evita que 1H/4H/1D muestren el mismo valor parcial.
- **OB Depth 1/2/5/10% sale del libro live** (WS mantenido por diffs), no de un snapshot REST truncado. Una banda se publica solo cuando se cumplen AMBAS: (a) **time-gate** desde el último seed/swap (1%/2%: 5 min; 5%: 30 min; 10%: 60 min) en timestamp de evento del exchange, y (b) **reach** (≥2 niveles más allá del borde en cada lado). Un cambio de `generation` del libro reinicia la edad; sin la clave, cuenta desde el primer snapshot visto. Si no hay cobertura, `ob_depth_*` y `ob_depth_pressure` son `null` y el panel muestra `—` con tooltip "libro incompleto, se está rellenando". **Binance no publica una referencia de profundidad más allá de 5%**: el valor de 10% es una lectura del mismo libro live con time-gate conservador de 60 min, no una banda oficial validada contra un endpoint de referencia.
