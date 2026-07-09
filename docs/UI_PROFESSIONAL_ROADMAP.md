# RTB-Flow — Roadmap de Interfaz Profesional (UI)

> **Objetivo:** llevar el frontend de RTB-Flow de "herramienta de monitoreo funcional" a
> **terminal de order flow profesional**, sin cambiar el producto (bots-first) ni tocar la
> profundidad de datos (que ya es la ventaja competitiva). El benchmark NO son dashboards de
> bots genéricos (FreqUI/Jesse), sino terminales de order flow y microestructura
> (Flowsurface, TapeFlow, order-book-heatmap).

**Estado:** en progreso (Fases 1 y 2 mayormente entregadas). Este documento es la fuente de verdad del trabajo de UI.
**Prioridad del producto:** la UI es prioridad #3 (monitoreo/debug), detrás de bots rentables (#1)
y AI Engine (#2). Este roadmap NO debe desviar recursos de esos dos, pero sí profesionalizar la
capa visual de forma incremental y de bajo riesgo.

> **Estado real (actualizado 2026-07-09).** El encabezado original decía "planificado, sin empezar";
> quedó desactualizado. Lo entregado y verificado en el código a la fecha:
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
> Pendiente real: Fase 3 (canvas heatmap/footprint, overlays, sparklines, TF linking — requiere librería
> de canvas), migración inline→tokens continua, y los ítems de "AGREGAR" (§5).

---

## 1. Diagnóstico (verificado contra el código real)

RTB-Flow ya supera al OSS típico en **datos y pipeline** (DOM, footprint, depth analytics,
~750+ indicadores multi-TF, convergencia YAML, ladder Cribado → Replay Nautilus → paper → real).
La brecha es de **producto visual**: layout, performance de render, charts y comodidades de
terminal (alertas, hotkeys, layouts persistentes).

### Hallazgos confirmados en el código (anclas reales)

| Hallazgo | Evidencia | Impacto |
|----------|-----------|---------|
| **~1900 estilos inline** (`style={{}}`) repartidos en **70 componentes** (diagnóstico original; hoy ~1760 en 86 archivos `.tsx/.jsx`, migración inline→tokens en curso) | `frontend/src/**/*.{tsx,jsx}` | Inconsistencia visual + difícil de mantener/unificar |
| **Scroll horizontal obligatorio** | `frontend/src/pages/TradingPage.jsx:314` → `minWidth: '2400px'` en el grid principal | UX hostil en monitores < ultrawide |
| **Tailwind v4 instalado pero subutilizado** | `package.json` (`@tailwindcss/vite` + `tailwindcss@4.2.1`), wired en `vite.config.js:3,6` y `frontend/src/styles/globals.css` | Ya tenés la herramienta idiomática para tokens (`@theme`); no hace falta `tailwind.config.js` en v4 |
| **5 componentes muertos** (archivos existen, cero imports) | `SignalPanel.jsx`, `StrategiesTable.jsx`, `SignalHistoryTable.jsx`, `P1AlertsPanel.jsx`, `NakedVpocsTable.jsx` | Ruido; borrado seguro |
| **Nautilus UI más madura que TradingPage** | 12 archivos de test en `components/nautilus/` vs 3 en dashboard live | Hay patrones para portar (ControlBar, RollingMetricsBar, export) |

### Corrección al análisis original (IMPORTANTE)

El análisis externo afirmaba que `OHLCChart` usa **lightweight-charts (LWC)**. **Es falso.**
`package.json` tiene **`recharts`**, NO `lightweight-charts`. Consecuencia directa para la Fase 3:
recharts **no** da canvas 60fps para heatmap L2 histórico ni footprint chart. Esas features
requieren **agregar** una librería de canvas (lightweight-charts o canvas propio), no "reutilizar"
lo existente. Presupuestar en consecuencia (semanas, no un sprint).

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

### FASE 1 — Profesionalizar sin cambiar el producto  · *2–4 semanas · riesgo bajo*

| # | Acción | Detalle | Archivos/entrada | Impacto | Esfuerzo |
|---|--------|---------|------------------|---------|----------|
| 1.1 | **Design system con tokens** | Centralizar los hex de `FRONTEND_STYLE_GUIDE.md` en CSS vars / `@theme` de Tailwind v4. Crea el vocabulario, no migra todavía. | `frontend/src/styles/globals.css` | Base para todo lo demás | Medio |
| 1.2 | **Borrar componentes muertos** | Eliminar (o mover a `_archive/`) los 5 huérfanos. | `SignalPanel.jsx`, `StrategiesTable.jsx`, `SignalHistoryTable.jsx`, `P1AlertsPanel.jsx`, `NakedVpocsTable.jsx` | Baja ruido | Bajo |
| 1.3 | **Virtualizar tablas pesadas** | Aplicar `@tanstack/react-virtual` (ya instalado) al tape y señales. | `AggressiveOrders.jsx`, `LiquidationsTable.jsx`, `SignalsHistoryPanel.jsx` | Fluidez con miles de datos/s | Medio |
| 1.4 | **Panel de alertas sonoras + toast** | Sonido/toast por detector: whale, cascade liq, spoofing, señal LONG/SHORT. Inspiración: AlertManager de Flowsurface/TapeFlow. | nuevo `components/alerts/` | Alto | Bajo |
| 1.5 | **Atajos de teclado** | 1–5 para columnas, Space pausar tape, `?` ayuda. | nuevo hook `hooks/useHotkeys.js` | Alto | Bajo |
| 1.6 | **Indicador de latencia por panel** | Edad del dato por widget (no solo el header global). | por componente / hook de freshness | Medio | Bajo |
| 1.7 | **Migrar inline → clases (arranque)** | Empezar por `Header`, `DomTable`. Incremental. | `Header.jsx`, `DomTable.jsx` | Consistencia | Medio (continuo) |

### FASE 2 — Layout profesional  · *1–2 meses*

| # | Acción | Detalle | Impacto | Esfuerzo |
|---|--------|---------|---------|----------|
| 2.1 | **Layout dockable** | `react-grid-layout` o `flexlayout-react`: columnas redimensionables/movibles. | Alto | Alto |
| 2.2 | **Eliminar `minWidth: 2400px`** | Breakpoints: ultrawide completo → 3 cols en 1920px → modo compacto. Sacar scroll horizontal obligatorio. | Alto | Medio |
| 2.3 | **Presets de layout** | Vistas por rol: **Scalping**, **Depth**, **Research**. Guardadas en `localStorage` (`rtb.workspace.v1`), igual que col5 hoy. | Alto | Medio |
| 2.4 | **Modo foco** | Un panel (DOM o Footprint) a pantalla completa con un click. | Medio | Bajo |

### FASE 3 — Visualización de nivel institucional  · *cuando tenga sentido*

> ⚠️ Requiere **agregar** una librería de canvas (LWC o canvas propio). recharts NO alcanza.

| # | Acción | Prioridad scalping | Notas |
|---|--------|--------------------|-------|
| 3.1 | **Heatmap histórico DOM (canvas)** | Alta | Estilo Flowsurface. Los datos depth HF ya existen en legacy. |
| 3.2 | **Footprint como chart canvas** (no solo tabla) | Media-alta | Convive con la tabla actual, no la reemplaza. |
| 3.3 | **Charts en dashboard con overlays** VWAP/VPOC/VAH-VAL | Media | Sobre lib de canvas nueva; hoy el chart es recharts (limitado). |
| 3.4 | **Mini sparklines en tablas** OI/CVD/Delta | Media | Lectura rápida multi-TF. |
| 3.5 | **Linking TF** | Media | Click en fila 5m resalta filas 15m/1h relacionadas. |

### FASE 4 — Estabilidad y confianza

| Mejora | Estado actual | Meta |
|--------|---------------|------|
| Tests de componentes live | 3 (`DomTable`, `OITable`, `NetPositionTable`) | Cubrir Footprint, Liquidations, SignalsHistory |
| Playwright visual | Solo smoke de Nautilus | Golden screenshots de TradingPage |
| Error boundaries por columna | Un crash de panel puede afectar todo | Aislar col1–col5 |
| Storybook / catálogo de paneles | No existe | Documentar variantes WARM-UP / MATURE |

---

## 4. Qué MEJORAR (transversal)

1. **Consistencia visual** — muchos paneles con headers/borders distintos pese a la guía de estilo.
2. **Performance** — el throttle de DOM (750ms) está bien; falta virtualización en tape y señales.
3. **Jerarquía visual** — 15 tablas en col5 abruman; resolver con presets por rol (Scalper, Swing context, Depth).
4. **Navegación entre páginas** — los deep-links Analysis → `/#panel-X` ya existen; falta un hub "ir al indicador".
5. **Portar patrones de Nautilus UI** — ControlBar, métricas rolling, export → a TradingPage.
6. **TypeScript gradual** — ✅ hecho para `stores/`, `hooks/`, `utils/` y `config/` (todos `.ts`). El
   grueso de `components/` y `pages/` ya es `.tsx`; solo restan como `.js` los archivos de test y
   `src/test/setup.js`. Migración incremental por bajo riesgo.

---

## 5. Qué AGREGAR (priorizado para scalping)

| Feature | Impacto | Esfuerzo |
|---------|---------|----------|
| Alertas sonido + toast por detector | Alto | Bajo |
| Presets de layout | Alto | Medio |
| Heatmap L2 histórico | Alto | Alto |
| Convergence mini-widget (score del YAML activo) | Alto para bots | Medio |
| Session stats bar (VWAP sesión, delta sesión, rango) | Medio | Bajo |
| Comparador backtest vs live (mismo trade) | Alto para fidelity | Medio |
| Panel "freshness por indicador" | Medio | Bajo |

---

## 6. Qué QUITAR o archivar

| Elemento | Motivo |
|----------|--------|
| `SignalPanel`, `StrategiesTable`, `SignalHistoryTable`, `P1AlertsPanel` | Ya removidos del dashboard (cero imports); borrar o mover a `_archive/` |
| `NakedVpocsTable` standalone | Info integrada en Volume Profile |
| Duplicación Delta (`DeltaTable` vs `DeltaEnhancedTable`) | Consolidar en uno |
| `BacktestPage` legacy | Marcar deprecated; unificar en `/nautilus` |
| Scroll horizontal obligatorio (`minWidth: 2400px`) | UX hostil; reemplazar por layout responsive |

> **NO quitar tablas de indicadores** — son el moat. El problema es presentación, no cantidad de datos.

---

## 7. Lo que NO hacer (guardrails)

- ❌ NO copiar dashboards de bots genéricos (FreqUI/Jesse) — no es el benchmark.
- ❌ NO meter order entry manual prominente — el producto es bots-first.
- ❌ NO reescribir los 1900 inline styles de golpe — migración incremental.
- ❌ NO borrar tablas de indicadores para "simplificar".
- ❌ NO asumir que `OHLCChart` usa LWC — usa recharts; canvas requiere librería nueva.

---

## 8. Roadmap visual (secuencia por ROI)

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
- **Nautilus parcial (SCREENING-only):** `depth_actor`/`wall_actor`/`stacking_actor`/`exhaustion_actor`
  sobre `BucketedDepthSnapshot` ($100) → ~8 keys recuperables; sin full L2 tick replay; no válido para
  paper/real hasta raw L2 + fills book-aware (ver `docs/NAUTILUS_STATUS.md`, `docs/BACKTEST_INDICATOR_TIERS.md`).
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

- **Fase 0 — Fundamentos:** documentar coverage depth backtest-vs-live (ya reflejado en
  `BACKTEST_INDICATOR_TIERS.md` + `NAUTILUS_STATUS.md`); activar/probar `DepthL2RawRecorder` en el
  supervisor y verificar que diffs+checkpoints permiten reconstrucción; tests de determinismo/fidelidad
  para ≥2 detectores depth (ej. passive walls snapshot vs replay bucketed).
- **Fase 1 — Visualización (alto impacto, bajo riesgo backend):** `LiquidityHeatmap` canvas
  precio×tiempo (estilo Elenchev) con overlay de deltas agresivos y controles (interval, #niveles,
  escala log/linear, presets de ventana); mejorar `DomTable`/`FootprintLiveTable` con canvas bars +
  virtualización + colores semánticos por TF; tooltips ricos (contrib %, z-score histórico,
  persistencia, qty vs peak); "center + follow price" robusto y linked con otros paneles.
- **Fase 2 — Analytics/estudios:** exponer detectores depth como "estudios" togglables con historial;
  LOB Imbalance acumulado / VPIN-lite / resiliencia; triggers/alerts desde depth (patrón VisualHFT
  sobre z-score walls + imbalance); historial de walls/cambios en UI.
- **Fase 3 — Fidelidad backtest + replay (crítico):** extender `BucketedDepthSnapshot` o crear
  `L2DepthEvent` para raw L2; portar/adaptar `PassiveLevelTracker`/`BookTracker` como actores; soporte
  replay L2 en `BacktestEngine` (reconstruir libro desde diffs/checkpoints + aggTrades → fills
  book-aware, el "P1.3"); modo "replay DOM" con scrub; tests live vs reconstrucción; actualizar
  `STRATEGY_PROMOTION_WORKFLOW.md` con gates para estrategias depth-dependent.
- **Fase 4 — Perf/robustez:** BroadcastQueue + object reuse; límite de profundidad enviada
  configurable; export de datos DOM (CSV/imagen); presets de layout con DOM grande.

**Priorización (foco Ramiro):** (1) heatmap + mejoras visuales, (2) replay + port Nautilus depth para
validar estrategias con DOM, (3) estudios/alertas, (4) perf. **No hacer:** click-to-trade full ladder,
L3 completo sin data L3 real, reescribir todo en canvas si las tablas actuales bastan.

**Guardrails:** fidelity primero (nada que afecte señales/backtest sin tests de determinismo); Nautilus
para todo lo nuevo (Legacy solo mantenimiento); retención inteligente del L2 raw (crece rápido).

---

## 11. Referencias

- Benchmark order flow: [Flowsurface](https://github.com/flowsurface-rs/flowsurface),
  [TapeFlow](https://github.com/ianfigueroa/TapeFlow),
  [order-book-heatmap](https://github.com/Elenchev/order-book-heatmap).
- Guía de estilo interna: `docs/FRONTEND_STYLE_GUIDE.md` (paleta semántica por TF — OBLIGATORIA).
- Layout actual: `frontend/src/pages/TradingPage.jsx` (grid de 5 columnas).
