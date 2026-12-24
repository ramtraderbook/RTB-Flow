# Frontend Style Guide — RTB-Flow v1.0

Guía de referencia visual para el frontend. Todo agente o desarrollador que trabaje en componentes UI DEBE seguir estas especificaciones.

---

## 1. Paleta de Colores por Timeframe

**REGLA INQUEBRANTABLE:** Los colores de timeframe se usan para identificar visualmente el horizonte operativo de cada fila/dato. NO cambiar sin actualizar este documento.

| Rol | Timeframe | Horizonte | Texto / Badge | Fondo Badge | Hex |
|-----|-----------|-----------|---------------|-------------|-----|
| **Scalping** | 5m | 8h | 🟢 Esmeralda | `#0a2a20` | `#34d399` |
| **Intradía** | 15m | 16h | 🩵 Cyan/Teal | `#0a2a30` | `#22d3ee` |
| **Intradía-L** | 1h | 1d | 🔵 Azul | `#1e3a5f` | `#60a5fa` |
| **Contexto/IA** | 4h | 7d | 🟣 Púrpura | `#2d1f4a` | `#a78bfa` |
| **Macro/IA** | 1D | 1m | 🟠 Naranja | `#3a2015` | `#fb923c` |

### Progresión visual

```
Corto plazo ─────────────────────────────────────────► Largo plazo

  5m         15m         1h          4h          1D
  🟢  ───►   🩵  ───►   🔵  ───►   🟣  ───►   🟠
esmeralda   cyan/teal    azul      púrpura    naranja
#34d399     #22d3ee     #60a5fa    #a78bfa    #fb923c
```

### Dónde aplicar estos colores

- Badges de rol junto al label del TF (ej: "5m" + badge "Scalping")
- Puntos de color en leyendas/footers
- Labels de horizonte operativo en tablas por TF
- **Cualquier dato agrupado por timeframe** que necesite identificación visual

### Dónde NO aplicar estos colores

- Estados de selección de UI (botones activos en DOM, thresholds)
- Navegación del header
- Estados de conexión
- Datos lógicos (positivo/negativo/neutral/warning)

---

## 2. Colores Semánticos (Lógica de Trading)

**NO CAMBIAR NUNCA** — estos colores codifican decisiones de trading y lectura de flujo.

### Señal direccional

| Estado | Color | Hex | Uso |
|--------|-------|-----|-----|
| Positivo / Alcista / Compras | 🟢 Verde | `#22c55e` | Delta positivo, CVD subiendo, BUYERS, COMPRAS, precio sobre VWAP |
| Negativo / Bajista / Ventas | 🔴 Rojo | `#ef4444` | Delta negativo, CVD bajando, SELLERS, VENTAS, precio bajo VWAP |
| Neutral | ⚪ Gris | `#94a3b8` | Sin sesgo claro, FLAT, NEUTRAL |
| Advertencia / Alerta | 🟡 Amarillo | `#f59e0b` | Datos insuficientes, carga incompleta, taps activos, spikes |

### Estado informativo

`--color-info: #3b82f6` es un tono de datos para estados informativos, como badges de modo de ejecución Nautilus, plan/cache y tono info. Es distinto de `--color-focus-ring: #A5B4FC`, reservado al foco de interfaz.

### Variantes de intensidad (solo para fondos/barras, NO para texto de decisión)

| Uso | Claro | Oscuro |
|-----|-------|--------|
| Verde fondo | `#4ade80` | `#052e16`, `#166534` |
| Rojo fondo | `#f87171`, `#f43f5e` | `#7f1d1d`, `#450a0a` |
| Amarillo fondo | `#fbbf24` | `#451a03`, `#1c1507` |

### Regla general

- **Texto de datos:** usar color semántico directo (`#22c55e` / `#ef4444` / `#94a3b8`)
- **Badges:** color semántico sobre fondo con opacidad (ej: `rgba(34,197,94,0.1)`)
- **Barras/Fondos:** variantes oscuras para backgrounds, variantes claras para highlights

---

## 3. Colores de Modo de Mercado

| Modo | Color | Hex |
|------|-------|-----|
| TRENDING_BULLISH | 🟢 Verde | `#22c55e` |
| TRENDING_BEARISH | 🔴 Rojo | `#ef4444` |
| RANGE | 🟡 Amarillo | `#f59e0b` |
| TRANSITION | 🟣 Púrpura | `#a855f7` |

---

## 4. Colores de Señales de Trading

| Señal | Color | Hex |
|-------|-------|-----|
| LONG | 🟢 Verde | `#22c55e` |
| SHORT | 🔴 Rojo | `#ef4444` |
| CLOSE_LONG | 🟢 Verde oscuro | `#10b981` |
| CLOSE_SHORT | 🟠 Naranja | `#f97316` |

---

## 5. Colores de Régimen y Actividad

La excepción de contraste L8 reemplaza los antiguos grises oscuros `#475569` y `#64748b` por el neutral de datos `#94a3b8` para estados poblados neutrales, bajos, DEAD, offline o stopped. DEAD, LOW y NEUTRAL se distinguen por su etiqueta, no solo por el color. Los valores vacíos o nulos usan texto muted `#8E97C0`; los estados poblados no son valores vacíos. Los colores específicos de régimen indicados abajo, como LOW azul, se conservan.

### Volume Regime

| Régimen | Color | Hex |
|---------|-------|-----|
| EXPLOSIVE | 🔴 Rojo | `#ef4444` |
| HIGH | 🟡 Amarillo | `#f59e0b` |
| NORMAL | ⚪ Gris | `#94a3b8` |
| LOW | 🔵 Azul | `#3b82f6` |
| DEAD | ⚪ Gris neutral | `#94a3b8` |

### Trade Activity Regime

| Régimen | Color | Hex |
|---------|-------|-----|
| FRENZY | 🔴 Rojo | `#ef4444` |
| ACTIVE | 🟡 Amarillo | `#f59e0b` |
| NORMAL | ⚪ Gris | `#94a3b8` |
| QUIET | 🔵 Azul | `#3b82f6` |
| DEAD | ⚪ Gris neutral | `#94a3b8` |

### Volume/Trade Divergence

| Tipo | Color | Hex |
|------|-------|-----|
| WHALE | 🟡 Amarillo | `#f59e0b` |
| RETAIL | 🔴 Rojo | `#ef4444` |
| NEUTRAL | ⚪ Gris | `#94a3b8` |

### Trend Direction

| Dirección | Color | Hex |
|-----------|-------|-----|
| SURGE | 🟢 Verde | `#22c55e` |
| RISING | 🟢 Verde claro | `#4ade80` |
| NORMAL | ⚪ Gris | `#94a3b8` |
| DECLINING | 🟡 Amarillo | `#f59e0b` |
| DEAD | ⚪ Gris neutral | `#94a3b8` |

---

## 6. Colores de DOM / Order Flow

| Elemento | Color | Hex |
|----------|-------|-----|
| Bids (compra pasiva) | 🔵 Azul | `#3b82f6` |
| Asks (venta pasiva) | 🔴 Rosa | `#f43f5e` |
| Buys agresivos | 🟢 Verde | `#22c55e` / `#4ade80` |
| Sells agresivos | 🔴 Rojo | `#ef4444` / `#f87171` |
| Precio actual | 🟡 Amarillo | `#f59e0b` |
| Whale (≥0.1 BTC) | 🟡 Amarillo | `#f59e0b` |

---

## 7. Colores de Depth / Módulo 3.2

| Alerta | Color | Hex |
|--------|-------|-----|
| SPOOFING | 🟡 Amarillo | `#eab308` |
| LAYERING | 🟠 Naranja | `#f97316` |
| FLIPPING | 🩵 Cyan | `#22d3ee` |
| SAT_ON_BID | 🟢 Verde | `#22c55e` |
| SAT_ON_OFFER | 🔴 Rojo | `#ef4444` |
| CHANNELING | 🔵 Azul claro | `#93c5fd` |

---

## 8. UI Chrome (Backgrounds, Borders, Textos)

Chrome usa Neural en ambos perfiles, con fuente única en `frontend/src/styles/globals.css`; `.gen-theme` referencia esos tokens. Se clasifica por uso, no por valor hexadecimal. Los colores de datos de las secciones anteriores se conservan salvo la excepción de contraste L8 para los antiguos grises oscuros (neutral de datos `#94a3b8`, distinto del texto muted). No aplicar colores de timeframe a navegación.

| Token | Valor |
|-------|-------|
| `--color-bg` | `#0B1026` |
| `--color-panel` | `#121A3A` |
| `--color-panel-alt` (inset) | `#080C1D` |
| `--color-surface-2` (elevada) | `#18224A` |
| `--color-row-alt` (fila cebra) | `#0D1330` |
| `--color-surface-3` | `#1F2B5C` |
| `--color-border-row` / `--color-border` / `--color-border-strong` | `#1A2450` / `#263366` / `#3A4A8C` |
| `--color-text` / `--color-fg` | `#F8F8FB` |
| `--color-text-secondary` / `--color-fg-dim` | `#B9C0DE` |
| `--color-text-muted` / `--color-fg-muted` | `#8E97C0` |
| `--color-primary` / `--color-primary-hover` | `#4F46E5` / `#6058F0` |
| `--color-primary-wash` | `rgba(79,70,229,.18)` |
| `--color-focus-ring` | `#A5B4FC` |
| `--color-scrollbar-thumb` / hover | `#3A4A8C` / `#4A5BA0` |
| `--radius-panel` | `10px` (token; no cambia radios existentes) |

Texto normal requiere contraste ≥4,5:1 y texto grande ≥3:1. Ratios WCAG calculados para los tokens y colores de datos que muestra el header:

| Texto | Bg `#0B1026` | Panel `#121A3A` | Row-alt `#0D1330` | Surface-2 `#18224A` | Surface-3 `#1F2B5C` | Inset `#080C1D` |
|-------|-------------:|----------------:|------------------:|--------------------:|--------------------:|----------------:|
| Primary `#F8F8FB` | 17,75 | 16,05 | 17,18 | 14,50 | 12,71 | 18,33 |
| Secondary `#B9C0DE` | 10,44 | 9,44 | 10,11 | 8,53 | 7,48 | 10,79 |
| Muted `#8E97C0` | 6,57 | 5,94 | 6,36 | 5,37 | 4,71 | 6,79 |
| Positivo `#22c55e` | 8,26 | 7,47 | 7,99 | 6,74 | 5,91 | 8,53 |
| Negativo `#ef4444` | 5,00 | 4,52 | 4,84 | 4,08 | 3,58 | 5,16 |
| Funding negativo `#f43f5e` | 5,12 | 4,63 | 4,96 | 4,19 | 3,67 | 5,29 |
| Warning `#f59e0b` | 8,76 | 7,92 | 8,48 | 7,16 | 6,27 | 9,05 |
| Info `#3b82f6` | 5,11 | 4,62 | 4,95 | 4,18 | 3,66 | 5,28 |
| Mark `#a78bfa` | 6,91 | 6,25 | 6,69 | 5,65 | 4,95 | 7,14 |

Info no alcanza 4,5:1 para texto normal sobre surface-2 ni surface-3: usar texto legible y el tono info como marcador. Muted sobre surface-3 alcanza 4,71:1 y cumple para texto normal. El rojo de datos `#ef4444` cumple sobre panel, bg, inset y filas cebra. Para texto pequeño rojo sobre surface-2, surface-3 o filas con wash de selección/hover que no alcance 4,5:1, conservar el tono como marcador rojo y usar texto normal legible; el color nunca es la única señal.

---

## 9. Tipografía

| Contexto | Font | Uso |
|----------|------|-----|
| Números / datos | `'JetBrains Mono', monospace` | Clase `.font-mono` |
| Texto general / títulos | `'Inter', sans-serif` | Default del body |
| Tamaño datos tablas | `11-12px` | Filas de indicadores |
| Tamaño badges | `8-10px` | Labels de rol, badges |
| Tamaño headers | `10px`, `letter-spacing: 0.05em` | Columnas de tablas |

---

## 10. Tema Dark Trading — Fundamentos

- **Fondo base:** `#0a0e17` (negro azulado profundo)
- **Paneles:** `#111827` o `#0d1117` con border `#1e293b`
- **Filas alternas:** `#1a2332` o `rgba(30,41,59,0.3)`
- **Scrollbars custom:** track `#111827`, thumb `#334155`
- **Flash animation:** `rgba(59, 130, 246, 0.25)` → transparent (0.6s)
- **Blink (desconectado):** opacity 1 → 0.2 (1s infinite)

---

## 10.5. Layout del Dashboard (TradingPage)

**5 columnas:** Órdenes Agresivas + Whales + Whale Percentiles (340px) | DOM + OB Depth (~420-490px) | Live Footprint + Passive Levels (~400-500px) | Histórico de Señales + Volume Analysis + Trade Activity (480-540px aprox.) | Indicadores (flex)

**Orden actual de paneles:**
1. **Columna 1:** Órdenes Agresivas (`AggressiveOrders`, default 0.01 BTC) + Whales (≥1 BTC) + Whale Percentiles apilados
2. **Columna 2:** DOM arriba + OB DEPTH — LIQUIDEZ abajo
3. **Columna 3:** LIVE FOOTPRINT arriba + Passive Levels (`DomPanel`) apilado debajo
4. **Columna 4:** Histórico de Señales arriba (`flex: 1`) + Volume Analysis + Trade Activity apilados debajo
5. **Columna 5 (configurable por el usuario):** ver sección 10.6 para detalles del picker y reglas de orden. Layout: **una tabla por fila, full-width**. Visibilidad controlada vía localStorage.

**Regla de UX para liquidaciones:**
- **RAW panel = tape-only.** Es el stream `forceOrder` sin interpretación de squeeze/exhaustion.
- Cabecera RAW: `NO EVENTS` cuando no hay tape; `WARM-UP` mientras acumula base; `BASELINE BUILDING` en lectura preliminar; `LIVE TAPE` cuando madura.
- Filas RAW: solo semántica de tape (`BUY` / `SELL`, `LONG LIQ` / `SHORT LIQ`, `CASCADE` si aplica, y estado de baseline).
- **Prohibido** en RAW: etiquetas tipo `SHORT SQUEEZE`, `LONG SQUEEZE`, `EXHAUSTION`, `CONTINUATION` o cualquier lectura interpretada.
- **OF panel = resumen interpretado multi-timeframe.** Aquí sí van dominancia, señal, contexto, severidad, percentiles y confianza.
- En OF, `readiness` manda la UX: `WARM-UP` / `PRELIM` / `MATURE`.
- `Pv`, `Pc` y `Conf` se muestran solo cuando el TF es `MATURE`; antes deben ir en `—`.
- El badge de dominancia en OF usa rojo para `LONGS` y verde para `SHORTS`; la señal usa verde para `SHORT_SQUEEZE` y rojo para `LONG_SQUEEZE`.
- `CASCADE` siempre es rojo/alerta en ambos paneles.
- `Liquidations Enhanced` sigue siendo el lugar para interpretación, contexto y severidad.

**Paneles removidos:** SignalPanel, StrategiesTable, SignalHistoryTable, P1AlertsPanel

### Reglas actuales de composición del layout

- **Histórico de Señales** vive en columna propia y debe ocupar el espacio vertical restante con scroll interno.
- **Volume Analysis** y **Trade Activity** viven debajo del Histórico de Señales en la misma columna para aprovechar altura disponible.
- **OB DEPTH** vive debajo de **DOM**, no en el bloque final de profundidad.
- **Columna 5** ya no usa pareo lateral entre paneles (`Imbalance ↔ Absorción`, `Delta ↔ CVD`, etc.). Cada tabla seleccionada se renderiza en una fila full-width siguiendo el orden canónico definido en `frontend/src/config/panelRegistry.ts` (ver sección 10.6).
- **Modo dockable (Fase 2.1 "Complete Dockable Trading Layout"):** el usuario puede activar "Modo dock" desde el header (`WorkspaceControls.tsx`) para arrastrar, reordenar y redimensionar CUALQUIER panel entre las 5 columnas — el orden/columna descripto en `panelRegistry.ts` es solo el DEFAULT, no una restricción fija. El modo `fixed` (default) sigue siendo el layout estático descripto arriba, byte-idéntico al pre-Fase-2.1.

### LIVE FOOTPRINT — Agrupación visual por timeframe

El backend entrega el profile base del footprint live en bins de **$10**, pero el frontend reagrupa la visualización por timeframe para reducir ruido:

| TF | Grupo visual |
|----|--------------|
| 1h | $10 |
| 4h | $100 |
| 1D | $250 |

**Regla:** esta agrupación es solo de presentación. Para que la tabla siga siendo coherente, el frontend recalcula sobre la vista agrupada:
- `VPOC`
- `Delta VPOC`
- `levels`
- `share_pct`, `buy_pct`, `sell_pct`

Esto permite una lectura más limpia en 4H y 1D sin tocar el backend.

### Reglas de color y badge para liquidaciones

| Elemento | Estado | Color |
|----------|--------|-------|
| RAW header | `LIVE TAPE` | Azul `#3b82f6` |
| RAW header | `BASELINE BUILDING` | Amarillo `#f59e0b` |
| RAW header | `WARM-UP` / `NO EVENTS` | Gris `#94a3b8` |
| OF readiness | `MATURE` | Verde `#22c55e` |
| OF readiness | `PRELIM` | Amarillo `#f59e0b` |
| OF readiness | `WARM-UP` | Gris `#94a3b8` |
| Dominancia `LONGS` | bearish flush | Rojo `#ef4444` |
| Dominancia `SHORTS` | bullish squeeze | Verde `#22c55e` |
| `CASCADE` | evento de alarma | Rojo `#ef4444` |

### Semántica de baseline

- `BASELINE BUILDING` significa que ya hay eventos, pero el backlog aún no alcanza la confianza necesaria para sacar conclusiones fuertes.
- `WARM-UP` significa que el panel todavía está juntando historia suficiente para pasar de tape bruto a lectura útil.
- `NO EVENTS` significa ausencia real de tape reciente; no debe confundirse con mercado tranquilo.
- `MATURE` significa que la lectura OF ya puede usar percentiles, confianza y contexto sin degradación.

---

## 10.6. Columna 5 — Tablas seleccionables por el usuario

La columna 5 del dashboard expone **16 tablas** de indicadores. El usuario elige cuáles ver desde un picker en la propia columna; el resto queda oculto. Selección persistida en `localStorage` y restaurada al recargar.

### Defaults al primer load

Cuando no hay preferencia guardada, se muestran solo estas cinco:

1. Price Levels
2. VWAP
3. Volume Profile
4. Delta Order Flow
5. Flujo por hora

El resto de las tablas (Open Interest, Net Position, Raw Liquidations, CVD, Imbalance, Absorción, Liquidations Enhanced, Trapped, Sweeps, Depth Alerts, Depth Signals) están disponibles pero ocultas hasta que el usuario las active.

### Orden canónico (fuente de verdad)

El `PANEL_REGISTRY` en `frontend/src/config/panelRegistry.ts` (filtrado a `defaultColumn: 5` vía `panelsForColumn(5)`) define el orden de renderizado por defecto. **En modo `fixed` (default) las tablas siempre aparecen en este orden, independientemente del orden en que el usuario las activa:**

```
Core         : levels, vwap, vp, oi
Order Flow   : netpos, raw-liq, delta, cvd, imbalance, absorption, liq-of, trapped, sweeps, hourly-flow
Depth        : depth-alerts, depth-signals
```

Activar `Sweeps` y luego `Imbalance` produce el mismo orden visual que activarlas al revés — `Imbalance` aparece arriba de `Sweeps` porque así lo dicta `PANEL_REGISTRY`.

En **modo `dockable`** (ver la nota agregada en "Reglas actuales de composición del layout" más arriba) este orden es solo el punto de partida: el usuario puede arrastrar cualquiera de estas tablas a otra columna o reordenarla libremente — el orden canónico de `PANEL_REGISTRY` sigue rigiendo el `defaultColumn`/`defaultOrder` que se restaura con "Restablecer diseño".

### Picker UI

- Botón **⚙ Tablas (N/16)** anclado a la esquina superior derecha de la columna 5.
- Click abre un popover con checkboxes agrupados por categoría (`Core`, `Order Flow`, `Depth`).
- Acciones rápidas: **Solo default** · **Mostrar todo** · **Ocultar todo**.
- Click fuera del popover lo cierra.

### Persistencia

- Key: `rtb.column5.visibleTables.v3` (bump de versión al cambiar defaults; pisa preferencias previas).
- Valor: objeto `{ [id]: boolean }` con los IDs declarados en `PANEL_REGISTRY` (campo `id`, solo presente en las entradas de columna 5).
- Escritura: `useEffect` serializa cada cambio del state inmediatamente.
- Lectura: `loadVisibleTables()` se ejecuta lazy al montar `TradingPage`. Si la key no existe, devuelve `DEFAULT_VISIBLE`.

### Reglas de render

- Una tabla por fila, `flexShrink: 0` para que cada panel mantenga su altura natural y la columna scrollee correctamente.
- Cada tabla envuelta en su shell (`indicator-panel-shell`, `--compact`, `--wide`, o `--delta`) según corresponda en `PANEL_REGISTRY`.
- El picker tiene `flexShrink: 0` y `position: relative` para anclar el popover sin afectar el scroll de la columna.

### Cambiar defaults o agregar tablas nuevas

1. Editar `PANEL_REGISTRY` en `frontend/src/config/panelRegistry.ts`: agregar/quitar entradas respetando el orden canónico deseado (`defaultOrder`).
2. Si cambian los defaults (`DEFAULT_VISIBLE`), **bumpear `STORAGE_KEY`** (v2 → v3, etc.) para que las preferencias guardadas con la versión anterior se descarten y los nuevos defaults tomen efecto en el próximo load.
3. Si se agregan tooltips a tablas nuevas, seguir el patrón de `AbsorptionTable.tsx` (componente `InfoTooltip` + objeto de contenido constante exportado).

---

## 11. Reglas de Uso

### SIEMPRE hacer

- Usar colores de timeframe para identificar horizonte operativo
- Mantener colores semánticos (verde=positivo, rojo=negativo) consistentes
- Usar monospace para datos numéricos
- Aplicar alternancia de filas en tablas largas

### NUNCA hacer

- Cambiar el color semántico de BUYERS/SELLERS/COMPRAS/VENTAS
- Usar colores de timeframe para estados de UI (selección, hover, active)
- Usar colores semánticos para decoración
- Cambiar la paleta de timeframe sin actualizar este documento
- Usar colores fuera de esta guía sin justificación documentada

---

## 12. Referencia Rápida — Copy/Paste

### Fuente única de verdad: `utils/colors.ts`

Todos los componentes DEBEN importar colores de timeframe desde `utils/colors.ts`:

```javascript
import { tfColor, TF_ROLE_COLORS } from '../utils/colors'

// Color de texto por TF
<span style={{ color: tfColor('5m'), fontWeight: 600 }}>{tf}</span>   // #34d399 esmeralda
<span style={{ color: tfColor('15m'), fontWeight: 600 }}>{tf}</span>  // #22d3ee cyan
<span style={{ color: tfColor('1h'), fontWeight: 600 }}>{tf}</span>   // #60a5fa azul
<span style={{ color: tfColor('4h'), fontWeight: 600 }}>{tf}</span>   // #a78bfa púrpura
<span style={{ color: tfColor('1D'), fontWeight: 600 }}>{tf}</span>   // #fb923c naranja

// Badge colors (para badges de rol)
const role = TF_ROLE_COLORS['Scalping']
// → { bg: '#0a2a20', text: '#34d399' }
```

### Valores hardcodeados (solo como referencia)

```javascript
// === TIMEFRAME COLORS (ROLE_COLORS) ===
const TF_COLORS = {
  '5m':  { bg: '#0a2a20', text: '#34d399', role: 'Scalping' },     // esmeralda
  '15m': { bg: '#0a2a30', text: '#22d3ee', role: 'Intradía' },     // cyan/teal
  '1h':  { bg: '#1e3a5f', text: '#60a5fa', role: 'Intradía-L' },   // azul
  '4h':  { bg: '#2d1f4a', text: '#a78bfa', role: 'Contexto/IA' },  // púrpura
  '1D':  { bg: '#3a2015', text: '#fb923c', role: 'Macro/IA' },     // naranja
}

// === SEMANTIC COLORS ===
const SEMANTIC = {
  positive:  '#22c55e',  // compras, delta+, alcista
  negative:  '#ef4444',  // ventas, delta-, bajista
  neutral:   '#94a3b8',  // sin sesgo
  warning:   '#f59e0b',  // alerta, datos insuficientes
}
```

---

## 13. Layout Responsive

El `TradingPage` define la arquitectura de 5 columnas como layout completo/default, pero el render es dinámico: solo se renderizan las columnas visibles (`visibleCols` + `gridTemplateColumns` derivado de `COLUMN_TRACKS`, según preset/toggles), de modo que un preset puede mostrar tan pocas como 3 columnas. Resuelve la responsividad con tres capas complementarias:

1. **Scroll horizontal del layout principal:** la grilla usa `width: '100%'` (sin `minWidth` fijo — se removió). Solo sobrevive una heurística blanda de ~2360px en `presetForWidth` (`frontend/src/config/layoutPresets.ts:44-51`) que elige el preset inicial según el viewport; no es un min-width de la grilla. Cuando las columnas visibles no entran, el contenedor padre habilita scroll horizontal sin reordenarlas.
2. **Columna de señales:** usa ancho `minmax(480px, 540px)` y stack vertical; el Histórico de Señales usa `flex: 1`, `min-height: 0` y scroll interno.
3. **Container Queries en columna 5:** la columna de indicadores declara `container-type: inline-size` con `@container indicator-column` para apilar filas automáticamente cuando el ancho real de esa columna no alcanza.
4. **Overflow por panel:** los wrappers `.indicator-panel-shell` usan `overflow-x: auto` como fallback para tablas anchas, evitando cortes visuales cuando un panel individual necesita más ancho.

**Regla crítica:** no usar `width: max-content` en la grilla principal del dashboard. Esa configuración genera expansión artificial del grid e inconsistencias con las container queries de la columna 5.

---

## 14. Paneles compactos de contexto operativo

Cuando un panel combine métricas por timeframe con métricas globales, separar explícitamente ambos alcances:

- Las métricas por timeframe deben usar columnas por TF y colores de rol (`TF_ROLE_COLORS`).
- Las métricas globales deben ir en una sección propia, sin columnas 1H/4H/1D.
- Los pares comparables deben quedar en la misma fila o columna para reducir carga cognitiva: `OB 5%` junto a `OB 10%`, `Net Long` junto a `Net Short`.
- En resúmenes compactos de orderbook, mostrar solo el ratio cuando el espacio es limitado; usar verde si domina BID (`ratio > 1`) y rojo si domina ASK (`ratio < 1`).

Ejemplo actual: `ORDER FLOW SNAPSHOT` (`frontend/src/components/FootprintLiveTable.tsx`) resume footprint/order flow por TF y contexto global sin mezclar alcances.

---

## 15. Formato numérico — Fuente única de verdad: `utils/format.ts`

**REGLA INQUEBRANTABLE:** todo número mostrado al usuario usa el contrato europeo/latino (**punto miles, coma decimal**, locale `es-AR`): `$95.432,50` · `1.234,5678 BTC` · `+0,45%`. Los ceros/nulos/`NaN` caen al sentinela `—`.

Los componentes **DEBEN** importar los helpers de `utils/format.ts` (y `utils/formatNumber.ts` para PnL/duraciones). **PROHIBIDO** hacer `toLocaleString`/`toFixed` a mano para datos mostrados.

```javascript
import { formatNumber, formatUSD, formatPriceLevel, formatPercent2, formatSigned } from '../utils/format'

formatNumber(1234.5)      // '1.234,50'
formatUSD(95432.5)        // '$95.432,50'
formatPriceLevel(95432.8) // '95.433' (sin decimales)
formatPercent2(1.23)      // '+1,23%'
formatSigned(-1234.56)    // '-1.234,56'
```

**Por qué importa:** `toLocaleString('es-ES')` **no agrupa** miles en el rango 1.000–9.999 (`1234,50` en vez de `1.234,50`); `toFixed()` produce formato en-US con punto decimal. Ambos rompen el contrato en silencio. `es-AR` agrupa desde 4 dígitos, que es el requerido. Formateadores locales con locale distinto (`es-ES`/`de-DE`/`es`/sin locale) son un bug — centralizar siempre en `utils/format.ts`.

> Los strings de detalle del Histórico de Señales usan el helper `fmtNum` de `config/signalsCatalog.ts`, también en `es-AR`.

---

## 16. Endpoints del backend — `config/endpoints.ts`

Los hooks **NUNCA** hardcodean el host del backend. Importan de `config/endpoints.ts`:

```javascript
import { API_BASE, WS_BASE } from '../config/endpoints'
```

Resolución (por prioridad):
1. **Env explícito:** `VITE_API_BASE_URL` / `VITE_WS_URL` (para deploy en otro host/puerto).
2. **Host actual:** `window.location.hostname:8000` — así funciona en `localhost` y también por **IP de LAN** sin configurar nada.
3. Fallback `localhost:8000`.

`WS_BASE` usa `wss://` automáticamente cuando la página es `https:` (evita mixed-content). En dev local el resultado es idéntico al hardcode viejo (`http://localhost:8000` / `ws://localhost:8000`).

Para acceder desde otra máquina/túnel/HTTPS, definir en un `.env` del frontend:

```
VITE_API_BASE_URL=https://mi-backend.ejemplo.com
VITE_WS_URL=wss://mi-backend.ejemplo.com
```
