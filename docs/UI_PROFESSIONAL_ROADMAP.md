# RTB-Flow — Roadmap de Interfaz Profesional (UI)

> **Objetivo:** llevar el frontend de RTB-Flow de "herramienta de monitoreo funcional" a
> **terminal de order flow profesional**, sin cambiar el producto (bots-first) ni tocar la
> profundidad de datos (que ya es la ventaja competitiva). El benchmark NO son dashboards de
> bots genéricos (FreqUI/Jesse), sino terminales de order flow y microestructura
> (Flowsurface, TapeFlow, order-book-heatmap).

**Estado:** en progreso; bases de Fases 1 y 2 y heatmap canvas entregados. Este documento separa implementación de validación visual pendiente.
**Prioridad del producto:** la UI es prioridad #3 (monitoreo/debug), detrás de bots rentables (#1)
y AI Engine (#2). Este roadmap NO debe desviar recursos de esos dos, pero sí profesionalizar la
capa visual de forma incremental y de bajo riesgo.

> **Estado reconciliado contra código (2026-11-05, base local `22ecf1f`).**
> Revisión estática de los elementos contrastados, no auditoría exhaustiva. Presencia de
> código/tests no equivale a tests ejecutados, QA visual,
> cumplimiento de FPS ni despliegue. No volver a implementar los elementos marcados ✅.
> Lo implementado:
> - **Fase 1:** tokens `@theme` en `frontend/src/styles/globals.css` (1.1 ✅), 5 componentes muertos
>   eliminados (1.2 ✅), virtualización de tape/señales (1.3 ✅), panel de alertas sonido+toast
>   `components/alerts/` (1.4 ✅), hotkeys `hooks/useHotkeys.ts` (1.5 ✅). Migración inline→clases (1.7)
>   sigue **en curso** (continua, por componente que se toca).
> - **Fase 2:** layout dockable (2.1 ✅), `minWidth:2400px` eliminado + min-widths responsive por columna
>   (2.2 ✅), presets de layout persistidos en `workspaceStore` (2.3 ✅), modo foco (2.4 ✅).
> - **Fase 4:** error boundaries por panel — `components/ErrorBoundary.tsx` envuelve cada panel de las
>   columnas 1–5 (fixed y dockable). ✅
> - **Transversal (§4.6) — TypeScript:** `stores/`, `hooks/`, `utils/` y `config/` migrados a `.ts`.
>   Solo restan como `.js` los archivos de test y `src/test/setup.js`.
>
> - **Fase 3.1:** heatmap canvas ✅ (`components/LiquidityHeatmap.tsx`, integrado en `DomPanel.tsx`),
>   con backfill histórico. Ver `docs/DOM_PANEL.md`; no requiere agregar una librería para existir.
>
> Pendiente: footprint como chart canvas (distinto de `FootprintLiveTable`), mejoras de visualización
> 3.3–3.5 sujetas a revisión puntual, migración inline→tokens y validación visual/rendimiento.
> §5 distingue propuestas de funcionalidades ya entregadas.

---

## 1. Diagnóstico (verificado contra el código real)

RTB-Flow ya supera al OSS típico en **datos y pipeline** (DOM, footprint, depth analytics,
~750+ indicadores multi-TF, convergencia YAML, ladder Cribado → Replay Nautilus → paper → real).
La brecha es de **producto visual**: layout, performance de render, charts y comodidades de
terminal (alertas, hotkeys, layouts persistentes).

### Diagnóstico original y estado reconciliado

Los conteos y comparaciones del diagnóstico original son históricos, no un inventario actual.

| Hallazgo | Evidencia | Impacto |
|----------|-----------|---------|
| **Estilos inline** (conteos históricos: ~1900 en 70 componentes; luego ~1760 en 86 archivos) | `frontend/src/**/*.{tsx,jsx}` | Migración incremental en curso; no se recontaron en esta revisión |
| **Restricción fija de 2400px eliminada** ✅ | `frontend/src/pages/TradingPage.tsx`: layout por columnas y modo foco | No repetir la eliminación; validar visualmente los tamaños objetivo |
| **Tailwind v4 instalado pero subutilizado** | `package.json` (`@tailwindcss/vite` + `tailwindcss@4.2.1`), wired en `vite.config.js:3,6` y `frontend/src/styles/globals.css` | Ya tenés la herramienta idiomática para tokens (`@theme`); no hace falta `tailwind.config.js` en v4 |
| **5 componentes muertos retirados** ✅ | `SignalPanel`, `StrategiesTable`, `SignalHistoryTable`, `P1AlertsPanel`, `NakedVpocsTable` ya no están en `frontend/src/` | No volver a planificar su borrado |
| **Cobertura live ampliada** ✅ | Existen tests de `FootprintLiveTable`, `LiquidationsTable`, `signals/SignalsHistoryPanel` y `ErrorBoundary` | Revisar calidad/casos faltantes; la presencia no prueba que pasen |

### Corrección al análisis original (IMPORTANTE)

El análisis externo afirmaba que `OHLCChart` usa **lightweight-charts (LWC)**. **Es falso.**
`OHLCChart` usa **`recharts`**, no `lightweight-charts`. Eso no significa que falte todo canvas:
`LiquidityHeatmap.tsx` ya dibuja mediante `canvas.getContext('2d')`, sin una librería nueva.
El futuro footprint chart necesita su propia decisión de renderizado; no asumir que agregar
una dependencia sea obligatorio ni que el heatmap existente cumpla un objetivo de FPS sin medirlo.

---

## 2. Principios que guían este roadmap

1. **La profundidad de indicadores es el moat — NO se toca.** El problema es presentación, no
   cantidad de datos. Nunca borrar tablas de indicadores para "simplificar".
2. **Migración incremental, no big-bang.** Los ~1900 inline styles se migran **componente por
   componente cuando se toca cada uno por otra razón**, no reescribiendo todo de golpe.
3. **Bots-first.** NO priorizar order entry manual prominente. La ejecución va por Nautilus live
   (Pasos 8–10), no por reinventar la UI de un exchange.
4. **Robar el "shell" profesional (layout, performance, alertas) de TapeFlow/Flowsurface**, no su
   modelo de datos (que es más pobre que el nuestro).
5. **Fidelity visible:** conectar la UI al ladder Cribado → Replay Nautilus → paper → real que ya existe.

---

## 3. Roadmap por fases (ordenado por ROI)

### FASE 1 — Base implementada; mejoras incrementales

1.1–1.5 están implementados según las evidencias del encabezado. 1.6 requiere revisión por panel;
1.7 sigue siendo trabajo continuo. La tabla conserva el alcance original, no una orden de rehacerlo.

| # | Acción | Detalle | Archivos/entrada | Impacto | Esfuerzo |
|---|--------|---------|------------------|---------|----------|
| 1.1 | **Design system con tokens** | Centralizar los hex de `FRONTEND_STYLE_GUIDE.md` en CSS vars / `@theme` de Tailwind v4. Crea el vocabulario, no migra todavía. | `frontend/src/styles/globals.css` | Base para todo lo demás | Medio |
| 1.2 | **Borrar componentes muertos** | Eliminar (o mover a `_archive/`) los 5 huérfanos. | `SignalPanel.jsx`, `StrategiesTable.jsx`, `SignalHistoryTable.jsx`, `P1AlertsPanel.jsx`, `NakedVpocsTable.jsx` | Baja ruido | Bajo |
| 1.3 | **Virtualizar tablas pesadas** | Aplicar `@tanstack/react-virtual` (ya instalado) al tape y señales. | `AggressiveOrders.jsx`, `LiquidationsTable.jsx`, `SignalsHistoryPanel.jsx` | Fluidez con miles de datos/s | Medio |
| 1.4 | **Panel de alertas sonoras + toast** | Sonido/toast por detector: whale, cascade liq, spoofing, señal LONG/SHORT. Inspiración: AlertManager de Flowsurface/TapeFlow. | nuevo `components/alerts/` | Alto | Bajo |
| 1.5 | **Atajos de teclado** | 1–5 para columnas, Space pausar tape, `?` ayuda. | nuevo hook `hooks/useHotkeys.js` | Alto | Bajo |
| 1.6 | **Indicador de latencia por panel** | Edad del dato por widget (no solo el header global). | por componente / hook de freshness | Medio | Bajo |
| 1.7 | **Migrar inline → clases (arranque)** | Empezar por `Header`, `DomTable`. Incremental. | `Header.jsx`, `DomTable.jsx` | Consistencia | Medio (continuo) |

### FASE 2 — Layout implementado; validación visual separada

2.1–2.4 tienen implementación en `TradingPage.tsx` y `workspaceStore.ts`. No volver a planificarlos
como ausentes; las pruebas visuales de resoluciones y usabilidad son una comprobación diferente.

| # | Acción | Detalle | Impacto | Esfuerzo |
|---|--------|---------|---------|----------|
| 2.1 | **Layout dockable** | `react-grid-layout` o `flexlayout-react`: columnas redimensionables/movibles. | Alto | Alto |
| 2.2 | **Eliminar `minWidth: 2400px`** | Breakpoints: ultrawide completo → 3 cols en 1920px → modo compacto. Sacar scroll horizontal obligatorio. | Alto | Medio |
| 2.3 | **Presets de layout** | Vistas por rol: **Scalping**, **Depth**, **Research**. Guardadas en `localStorage` (`rtb.workspace.v1`), igual que col5 hoy. | Alto | Medio |
| 2.4 | **Modo foco** | Un panel (DOM o Footprint) a pantalla completa con un click. | Medio | Bajo |

### FASE 3 — Visualización de nivel institucional  · *cuando tenga sentido*

> El heatmap ya usa canvas propio. Elegir tecnología solo para las piezas restantes;
> no presentar una nueva librería como prerrequisito de lo ya entregado.

| # | Acción | Prioridad scalping | Notas |
|---|--------|--------------------|-------|
| 3.1 | **Heatmap histórico DOM (canvas)** ✅ | Alta | `LiquidityHeatmap.tsx` + backfill L2; integrado en `DomPanel`. QA/FPS no certificados por esta revisión. |
| 3.2 | **Footprint como chart canvas** (no solo tabla) | Media-alta | Convive con la tabla actual, no la reemplaza. |
| 3.3 | **Charts en dashboard con overlays** VWAP/VPOC/VAH-VAL | Media | Sobre lib de canvas nueva; hoy el chart es recharts (limitado). |
| 3.4 | **Mini sparklines en tablas** OI/CVD/Delta | Media | Lectura rápida multi-TF. |
| 3.5 | **Linking TF** | Media | Click en fila 5m resalta filas 15m/1h relacionadas. |

### FASE 4 — Estabilidad y confianza

| Mejora | Estado actual | Meta |
|--------|---------------|------|
| Tests de componentes live | Existen suites de Footprint, Liquidations, SignalsHistory y otros paneles | Completar casos faltantes y verificar ejecución; no crear duplicados |
| Playwright visual | Solo smoke de Nautilus | Golden screenshots de TradingPage |
| Error boundaries por panel | Implementados en `TradingPage.tsx`, con `ErrorBoundary.test.jsx` | Mantener aislamiento y verificarlo al modificar paneles |
| Storybook / catálogo de paneles | No existe | Documentar variantes WARM-UP / MATURE |

---

## 4. Qué MEJORAR (transversal)

1. **Consistencia visual** — muchos paneles con headers/borders distintos pese a la guía de estilo.
2. **Performance** — `AggressiveOrders.tsx` y `signals/SignalsHistoryPanel.tsx` ya usan
   `useVirtualizer`. Medir carga real antes de ampliar u optimizar esa implementación.
3. **Jerarquía visual** — 15 tablas en col5 abruman; resolver con presets por rol (Scalper, Swing context, Depth).
4. **Navegación entre páginas** — los deep-links Analysis → `/#panel-X` ya existen; falta un hub "ir al indicador".
5. **Portar patrones de Nautilus UI** — ControlBar, métricas rolling, export → a TradingPage.
6. **TypeScript gradual** — ✅ hecho para `stores/`, `hooks/`, `utils/` y `config/` (todos `.ts`). El
   grueso de `components/` y `pages/` ya es `.tsx`; solo restan como `.js` los archivos de test y
   `src/test/setup.js`. Migración incremental por bajo riesgo.

---

## 5. Entregado y propuestas restantes (priorizado para scalping)

**Ya implementados:** alertas sonido/toast (`components/alerts/`), presets (`workspaceStore.ts`)
y heatmap L2 histórico (`LiquidityHeatmap.tsx`). No forman parte de una nueva cola de implementación.

Las siguientes propuestas requieren comprobar cobertura actual antes de definir trabajo:

| Feature | Impacto | Esfuerzo |
|---------|---------|----------|
| Convergence mini-widget (score del YAML activo) | Alto para bots | Medio |
| Session stats bar (VWAP sesión, delta sesión, rango) | Medio | Bajo |
| Comparador backtest vs live (mismo trade) | Alto para fidelity | Medio |
| Panel "freshness por indicador" | Medio | Bajo |

---

## 6. Qué QUITAR o archivar

| Elemento | Motivo |
|----------|--------|
| `SignalPanel`, `StrategiesTable`, `SignalHistoryTable`, `P1AlertsPanel` | ✅ Archivos retirados; no hay un borrado pendiente |
| `NakedVpocsTable` standalone | ✅ Retirado; no volver a crear una tarea de eliminación |
| Duplicación Delta (`DeltaTable` vs `DeltaEnhancedTable`) | `DeltaTable` ya no existe; se conserva `DeltaEnhancedTable.tsx`. No repetir esa consolidación |
| `BacktestPage` legacy | ✅ Ya no existe en `frontend/src/`; no planificar su retiro otra vez |
| Restricción fija `minWidth: 2400px` | ✅ Eliminada; conservar QA responsive como validación aparte |

> **NO quitar tablas de indicadores** — son el moat. El problema es presentación, no cantidad de datos.

---

## 7. Lo que NO hacer (guardrails)

- ❌ NO copiar dashboards de bots genéricos (FreqUI/Jesse) — no es el benchmark.
- ❌ NO meter order entry manual prominente — el producto es bots-first.
- ❌ NO reescribir los 1900 inline styles de golpe — migración incremental.
- ❌ NO borrar tablas de indicadores para "simplificar".
- ❌ NO asumir que `OHLCChart` usa LWC ni que todo canvas requiere librería nueva: el heatmap ya usa canvas propio.

---

## 8. Secuencia histórica por ROI (no una cola de trabajo nueva)

Las bases S1–S3 y la parte heatmap de S4 ya tienen implementación. Conservar el footprint chart
y las validaciones que falten como trabajos separados; no repetir los hitos entregados.

```
Tokens + borrar muertos  ──▶  Virtualización + alertas + hotkeys  ──▶  Layout dockable + presets  ──▶  Canvas footprint + heatmap L2  ──▶  Convergence widget + parity live/backtest
   (Fase 1 base)               (Fase 1 comodidad)                      (Fase 2)                        (Fase 3)                         (Fase 3-4 avanzado)
```

| Sprint | Entregable | Resultado percibido |
|--------|-----------|---------------------|
| S1 | CSS tokens + borrar muertos + 2 componentes migrados | "Se ve más pro" |
| S2 | Virtualización + alertas + hotkeys + presets col5 | "Es usable 8h seguidas" |
| S3 | Grid layout dockable + responsive (sin scroll 2400px) | "Parece terminal real" |
| S4 | Heatmap L2 + footprint canvas | "Compite con Flowsurface en lectura" |

---

## 9. Criterios de éxito (medibles)

Son criterios de aceptación, no resultados medidos por esta revisión documental.

- **Fase 1:** cero inline styles nuevos en componentes tocados; los 5 muertos eliminados; tape y
  señales virtualizados sin caída de FPS con carga alta; alertas sonoras disparan por detector;
  suite de tests (`cd frontend && npm test`) verde.
- **Fase 2:** TradingPage usable sin scroll horizontal en 1920px; ≥3 presets de layout persistidos;
  paneles redimensionables.
- **Fase 3:** heatmap L2 y footprint canvas renderizando a ≥30 FPS con datos reales.
- **Fase 4:** cobertura de tests en Footprint/Liquidations/SignalsHistory; golden screenshots de
  TradingPage en CI; error boundaries aislando cada columna.

---

## 10. Workstream — Visualización profesional del DOM (Módulo 3.2)

> Consolidado desde el informe `DOM_PROFESSIONAL_IMPROVEMENT_REPORT.md` (2026-07-04, ahora
> retirado). Es el sub-roadmap de profundidad/DOM del roadmap de UI de arriba: se cruza con la
> Fase 1 (heatmap/alertas), Fase 2 (layout) y sobre todo la Fase 3 (canvas + fidelidad L2).

### Estado actual (diagnóstico)

- **Backend Legacy sólido:** `DOMProcessor` (libro vía diffs @depth@100ms + footprint agresivo por
  bucket $10, `dom_update` throttled ~500ms), Módulo 3.2 completo (`book_tracker`, `passive_level_tracker`
  con z-score MAD por bandas TIGHT/MEDIUM/WIDE + anti-spoof 30s + tracked walls + SQLite restore 14d,
  y detectores pulling/stacking/walls/spoofing/layering/exhaustion/flipping). Recorders 30s SQLite +
  1s Parquet + `depth_l2_raw_recorder` (diffs crudos + checkpoints U/u/pu, infrautilizado).
- **Nautilus parcial (SCREENING-only):** actores DOM/WALLS/STACKING/EXHAUSTION sobre
  `BucketedDepthSnapshot` ($100), más `LayeringActor` sobre `RawL2Snapshot`, ya implementados.
  Requieren fresh Replay Nautilus: Cribado no tiene feed depth y los rechaza. El replay
  `nautilus_l2_fill` también existe, pero es EXPERIMENTAL/non-promotable; ni el feed crudo ni ese
  modo conceden promoción. Falta calibración book/queue/fill y portar los detectores restantes.
  Ver `docs/NAUTILUS_STATUS.md` y `docs/BACKTEST_INDICATOR_TIERS.md`.
- **Gaps para "profesional":** viz básica (no llega a Bookmap/VisualHFT), DOM/Depth mayormente live-only,
  sin replay histórico del libro (scrub temporal), sin linked-brushing DOM↔charts, tooltips limitados,
  detectores no expuestos como "estudios" togglables.

### Referencias OSS estudiadas

| Repo | Aporte principal |
|------|------------------|
| [VisualHFT](https://github.com/visualHFT/VisualHFT) (~1.2k, C# WPF) | Arquitectura data-bus + plugins (connectors/studies), estudios derivados del LOB (VPIN, LOB Imbalance, Resilience), trigger engine + alerts. |
| [hftbacktest](https://github.com/nkaz001/hftbacktest) (~4.2k, Python+Rust) | Reconstrucción L2/L3 fiel, queue position, latencias feed+orden — el patrón de fidelidad que falta en backtest de depth. |
| [order-book-heatmap](https://github.com/Elenchev/order-book-heatmap) (~507, JS+D3) | Heatmap precio×tiempo de resting liquidity, overlay de deltas, aggregation, lección perf Canvas >> SVG. |

### Roadmap accionable (fases del informe DOM)

- **Fase 0 — Fundamentos:** coverage y captura/reconstrucción L2 tienen implementación.
  Revisar `BACKTEST_INDICATOR_TIERS.md`, `NAUTILUS_STATUS.md` y `DOM_PANEL.md`; una validación
  operativa de captura necesita datos/evidencia actuales, no volver a crear la infraestructura.
- **Fase 1 — Visualización:** `LiquidityHeatmap` canvas precio×tiempo y backfill histórico
  ya implementados. Revisar sus controles existentes antes de proponer extensiones; no rehacerlo.
  Propuestas separadas: mejorar `DomTable`/`FootprintLiveTable` con canvas bars +
  virtualización + colores semánticos por TF; tooltips ricos (contrib %, z-score histórico,
  persistencia, qty vs peak); "center + follow price" robusto y linked con otros paneles.
- **Fase 2 — Analytics/estudios:** exponer detectores depth como "estudios" togglables con historial;
  LOB Imbalance acumulado / VPIN-lite / resiliencia; triggers/alerts desde depth (patrón VisualHFT
  sobre z-score walls + imbalance); historial de walls/cambios en UI.
- **Fase 3 — Fidelidad backtest + replay:** feed `RawL2Snapshot`, piloto `LayeringActor` y
  carril `nautilus_l2_fill` ya existen. Lo pendiente es calibrar fidelidad book/queue/fill,
  portar detectores restantes y evaluar una UI de replay con scrub. Mantener la condición
  SCREENING-only/EXPERIMENTAL y los gates; existencia del replay no demuestra paridad live.
- **Fase 4 — Perf/robustez:** `BroadcastQueue` ya existe; evaluar optimizaciones de object reuse
  con mediciones separadas. Propuestas: límite de profundidad enviada
  configurable; export de datos DOM (CSV/imagen); presets de layout con DOM grande.

**Priorización dentro de este workstream (sin desplazar bots-first):** no rehacer heatmap ni
replay existentes. Elegir mejoras visuales o portados concretos cuando una estrategia los necesite;
calibración y validación operativa son trabajos distintos de implementar infraestructura. **No hacer:** click-to-trade full ladder,
L3 completo sin data L3 real, reescribir todo en canvas si las tablas actuales bastan.

**Guardrails:** fidelity primero (nada que afecte señales/backtest sin tests de determinismo); Nautilus
para todo lo nuevo (Legacy solo mantenimiento); retención inteligente del L2 raw (crece rápido).

---

## 11. Referencias

- Benchmark order flow: [Flowsurface](https://github.com/flowsurface-rs/flowsurface),
  [TapeFlow](https://github.com/ianfigueroa/TapeFlow),
  [order-book-heatmap](https://github.com/Elenchev/order-book-heatmap).
- Guía de estilo interna: `docs/FRONTEND_STYLE_GUIDE.md` (paleta semántica por TF — OBLIGATORIA).
- Layout actual: `frontend/src/pages/TradingPage.tsx` (grid de 5 columnas).
