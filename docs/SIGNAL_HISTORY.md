# HISTÓRICO DE SEÑALES

Panel de alertas discretas en tiempo real. Detecta **edges** (cambios de estado) en los indicadores y los muestra como un feed cronológico filtrable. Es **100% frontend** — no hace llamadas HTTP ni tiene suscripción WebSocket propia.

**Frontend:** `frontend/src/components/signals/SignalsHistoryPanel.jsx`  
**Título:** `HISTÓRICO DE SEÑALES`  
**Montado en:** `frontend/src/pages/TradingPage.jsx` — columna 5 del grid responsive

---

## Importante: dos componentes con nombres similares

| Componente | Estado | Descripción |
|-----------|--------|-------------|
| `frontend/src/components/signals/SignalsHistoryPanel.jsx` | **ACTIVO** | Panel en uso. Detecta edges en indicadores frontend. |
| `frontend/src/components/SignalHistoryTable.jsx` | **CÓDIGO MUERTO** | Removido del dashboard. Lee `useStore.signals` (señales del Motor de Señales LONG/SHORT). No se renderiza en ningún lugar. |

El backend (`database.py` tabla `signal_history`, `GET /api/signals/history`) alimentaba el componente **removido**, no el activo.

---

## Flujo de datos

```
Binance WS
    │
    ▼
ws_server.py → type:"indicator_update" (ciclo 2s)
    │
    ▼
useStore.js
  state.indicators  { general, orderflow }
  state.oi          { flush, divergence, trend_*, percentile_* }
  state.price       { last }
  state.lastUpdate  ← trigger de re-render
    │
    ▼
useSignalDetector.js  (montado una vez en App.jsx — side-effect puro)
  buildSnapshot(state) → snap { indicators.general, indicators.orderflow, oi, price }
  for each detector in signalsCatalog:
    result = detector.extract(currSnap, prevSnap)
    if result && debounce(2s) OK → pushSignal(...)
    │
    ▼
signalsStore.js (Zustand separado de useStore)
  signals[] — FIFO buffer, máximo 500 entradas
  filters   { CRITICAL, IMPORTANT, INFO }
    │
    ▼
SignalsHistoryPanel.jsx
  lee signals + filters → filtra + ordena DESC por ts → tabla
```

**Nota:** el Módulo 3.2 (depth) no está cubierto por `signalsCatalog`. Sus alertas llegan por un canal `depthAlerts` separado que no se integra aquí.

---

## Columnas de la tabla

| Columna | Header | Campo | Descripción |
|---------|--------|-------|-------------|
| 1 | `HORA` | `sig.ts` | Timestamp local formateado como `HH:MM:SS` |
| 2 | `N` | `sig.level` | Punto de color: rojo=CRITICAL, ámbar=IMPORTANT, azul=INFO |
| 3 | `INDICADOR` | `sig.source` | Calculador backend que produce la alerta (ej: `SweepDetector`, `OITracker`) |
| 4 | `SEÑAL` | `sig.label · sig.detail` | Label descriptivo + detalle contextual separados por ` · ` |
| 5 | `TF` | `sig.tf` | Badge coloreado por TF, o `—` para señales cross-TF |

**Colores de TF badge:**
- `5m` → verde `#34d399`
- `15m` → cyan `#22d3ee`
- `1h` → azul `#60a5fa`
- `4h` → violeta `#a78bfa`
- `1D` → naranja `#fb923c`

---

## Controles del panel

- **Toggle CRIT / IMP / INFO** — activa/desactiva niveles. Muestra el conteo actual de cada nivel en el buffer total.
- **Badge azul** en el header — total de señales en buffer (no filtrado).
- **Botón "Limpiar"** — vacía el buffer a `[]`.
- **Footer** — `Mostrando X de Y` (X = filas visibles según filtros, Y = total en buffer).

---

## signalsCatalog.js

**Archivo:** `frontend/src/config/signalsCatalog.js` (~1187 líneas, ~170 detectores)

Cada detector tiene la estructura:

```js
{
  id:      'sweep_detected_strong_extreme',  // clave única para debounce
  level:   'CRITICAL',                       // CRITICAL | IMPORTANT | INFO
  module:  '3.1',                            // módulo backend de origen
  source:  'SweepDetector',                  // calculador backend
  label:   'Sweep STRONG/EXTREME detectado', // descripción humana
  tf:      null,                             // timeframe o null si cross-TF
  extract(curr, prev) { ... }                // → { detail: '...' } | null
}
```

Reglas del catálogo:
- `extract` debe detectar un **edge** (transición), no un estado continuo. Si el valor es el mismo que en `prev`, no emitir.
- Si `prev === null` (primer snapshot): no emitir nunca (evita flood al conectar).
- El debounce de 2s se aplica **por `id`** en `useSignalDetector.js`, no dentro del detector.

**Módulos cubiertos:** 3.0 (general) y 3.1 (orderflow).

**Campos no disponibles en el catálogo** (ausentes en el backend export):
- `whale_burst_buy / whale_burst_sell` — no existe en backend
- `whale_activity_{tf}` — no existe en backend
- `naked_vpoc_detected` (bool edge) — backend solo expone listas/nearest, no bool detectado

---

## signalsStore.js

**Archivo:** `frontend/src/stores/signalsStore.js`

Zustand store independiente de `useStore`.

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `signals` | `Signal[]` | Buffer FIFO, máximo 500 entradas (las más viejas se descartan) |
| `filters` | `{ CRITICAL, IMPORTANT, INFO }` | Toggle por nivel, todos activos por defecto |
| `push(signal)` | acción | Agrega una señal al buffer |
| `clear()` | acción | Vacía el buffer |
| `toggleLevel(level)` | acción | Invierte el filtro de un nivel |

---

## Componente removido — SignalHistoryTable.jsx

`frontend/src/components/SignalHistoryTable.jsx` (108 líneas) — **código muerto**.

Mostraba señales del Motor de Señales (LONG/SHORT/CLOSE_LONG/CLOSE_SHORT) desde `useStore.signals` (buffer max 50). Fue explícitamente removido de `TradingPage.jsx` junto con `SignalPanel`, `StrategiesTable` y `P1AlertsPanel`.

El backend correspondiente sigue existente pero sin consumidor activo:
- **Tabla SQLite:** `signal_history` en `backend/storage/database.py` (líneas 56–71)
- **Endpoint REST:** `GET /api/signals/history?limit=50` en `backend/api/routes.py` (líneas 1529–1534)
- **Escritura:** `backend/main.py` líneas 865–903 via `WriteQueue`

No eliminar ese código backend sin evaluar si se reutilizará en Paso 8 (Motor de Ejecución).
