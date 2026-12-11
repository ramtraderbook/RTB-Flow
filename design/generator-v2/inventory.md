# Inventario de Generator · base para el rediseño

**Estado: inventario parcial; no usar como prueba de cobertura completa.** Fuentes inspeccionadas: página, configuración, store, preflight y componentes de resultados señalados abajo. Queda por completar la revisión exhaustiva de AUTO, controles de cache, detalle de trades y todos los campos de los endpoints antes de cerrar las propuestas. Las referencias son rutas desde la raíz y líneas aproximadas del checkout inspeccionado.

## Navegación y ciclo de vida

| Función / salida | Fuente | Lugar previsto en los diseños |
|---|---|---|
| Configuración; progreso; embudo milestone; resultados LLM o AUTO; historial; aviso global | `frontend/src/pages/GeneratorPage.tsx:65-120` | Navegación principal, lanzamiento, ejecución, resultados e historial |
| Estado idle, generación, backtesting, pausa, completado, detenido y error; sincronización de progreso y recuperación del run activo | `frontend/src/hooks/useGenerator.ts:275-335`, `frontend/src/pages/GeneratorPage.tsx:46-63` | Cabecera de ejecución y estado de conexión |
| Iniciar, detener, pausar, reanudar, seleccionar/cargar/eliminar run, ordenar, expandir, guardar estrategia, descargar YAML | `frontend/src/hooks/useGenerator.ts:310-335` | Acciones contextuales con confirmación cuando corresponda |
| Fases de carga/calentamiento/backtest y generación/evaluación; contadores total, probadas, pasaron, fallaron y tiempo | `frontend/src/components/generator/ProgressPanel.tsx:371-374,489-492,506-508,622-625,639-641,744-747,838` | Progreso y cronología |
| Actividad LLM por iteración y paso; aviso de actividad desactualizada | `frontend/src/components/generator/LLMResultsPanel.tsx:113-125,155-215` | Estado y detalle operativo |

## Configuración LLM

| Función / selección | Fuente | Lugar previsto |
|---|---|---|
| Carril milestone o clásico experimental; prompt v2; clásico no implica aprobación | `frontend/src/components/generator/ConfigPanel.tsx:443-448` | Selector de carril y explicación |
| Flags clásico: progreso exploratorio, memoria por evidencia, planificador, borrador estructurado, crítico causal, registro de investigación, panel de calidad y prompt v2 | `frontend/src/components/generator/ConfigPanel.tsx:450-468`; `frontend/src/hooks/useGenerator.ts:174-183` | Opciones experimentales avanzadas |
| Planificador separate / embedded (requiere borrador estructurado); crítico LLM consultivo (OpenAI o Anthropic directo) | `frontend/src/components/generator/ConfigPanel.tsx:469-484` | Opciones avanzadas con dependencias visibles |
| Proveedor y catálogo de modelos; default del modelo; estados de carga; temperatura adaptativa o manual | `frontend/src/components/generator/ConfigPanel.tsx:487-560`; `frontend/src/hooks/useGenerator.ts:144-151` | Modelo y parámetros avanzados |
| Brief obligatorio, máximo 4.000 caracteres; dirección LONG, SHORT, BOTH | `frontend/src/components/generator/ConfigPanel.tsx:561-607`; `frontend/src/hooks/useGenerator.ts:25` | Objetivo de investigación |
| Timeframes trigger 1m, 3m, 5m, 15m, 1h; contexto 1h, 4h, 1D | `frontend/src/components/generator/ConfigPanel.tsx:282-291,610-641` | Horizonte y contexto |
| Módulos general, orderflow, technical; depth no disponible en Cribado; filtros de familia/exclusión existen en configuración | `frontend/src/components/generator/ConfigPanel.tsx:293-296,643-663`; `frontend/src/hooks/useGenerator.ts:142,201` | Universo de indicadores; distinguir campos no expuestos en UI |
| Fechas desde/hasta y disponibilidad histórica | `frontend/src/components/generator/ConfigPanel.tsx:353,665-695` | Ventana de investigación |
| Iteraciones máximas, candidatas objetivo, presupuesto, fallos consecutivos, paciencia | `frontend/src/components/generator/ConfigPanel.tsx:696-751`; `frontend/src/hooks/useGenerator.ts:152-155` | Presupuesto y límites |
| Arquetipos momentum, reversión/rechazo, breakout, squeeze; todos o subconjunto | `frontend/src/components/generator/ConfigPanel.tsx:409-412,749-775` | Universo de hipótesis |
| Memoria off, ganadoras, aprendizajes, ambas; máximo de referencias | `frontend/src/components/generator/ConfigPanel.tsx:776-817`; `frontend/src/hooks/useGenerator.ts:158-162` | Memoria y evidencia |
| Fitness: PF mínimo, drawdown máximo, mínimo de trades y win rate, pérdidas consecutivas, PnL promedio con activación, estancamiento, payout | `frontend/src/components/generator/ConfigPanel.tsx:819-896`; `frontend/src/hooks/useGenerator.ts:141` | Objetivos financieros avanzados |
| Salidas: rangos SL, TP1/TP2 RR, duración, porcentaje de cierre TP1, trailing, invalidación de contexto y agotamiento (deny/optional/allow) | `frontend/src/components/generator/ConfigPanel.tsx:898-1021`; `frontend/src/hooks/useGenerator.ts:126-134` | Salidas avanzadas |
| Capital, apalancamiento y sonido de notificación | `frontend/src/components/generator/ConfigPanel.tsx:1027-1045` | Capital y preferencias |
| Sizing y parámetros, backtest precise, flags internos max_tokens, response_format y dry_run; no confundir campos del store con controles visibles | `frontend/src/hooks/useGenerator.ts:117-125,150-151,163,189-204` | Ficha de parámetros efectivos; no inventar controles existentes |
| Fallback de proveedor: incluir como estado/coste, no asumir que es un selector; desglose preflight incluye cambio de proveedor | `frontend/src/components/generator/LaunchReadiness.tsx:106-116` | Coste y estado del proveedor |

## Preflight y filtros

| Función / salida | Fuente | Lugar previsto |
|---|---|---|
| Piso automático de operaciones, mínimo y máximo diarios, tramos activos; piso PF experimental opcional | `frontend/src/components/generator/LaunchReadiness.tsx:7-32` | Actividad y filtro experimental |
| El PF de Cribado es aproximado y solo prefiltra; la aprobación exige Replay fresco y PF mínimo de fitness | `frontend/src/components/generator/LaunchReadiness.tsx:33-35,40-57` | Advertencia junto al filtro y resultados |
| Comprobar requisitos sin llamadas al modelo; `ready`, ventanas `design_window` / `holdout_window`, cobertura cache, proveedor y modelo, fechas ausentes, errores de configuración | `frontend/src/components/generator/LaunchReadiness.tsx:63-89`; `frontend/src/hooks/useGenerator.ts:231-250` | Revisión previa al lanzamiento |
| Exclusiones por datos faltantes de OI y liquidaciones: conteo, primer/último día, rangos y truncamiento | `frontend/src/components/generator/LaunchReadiness.tsx:90-99` | Cobertura y exclusiones |
| Objetivos efectivos, presupuesto, estimación realista y peor caso, desglose diseñador/planificador/reparación/crítico/fallback, advertencias de precios y costo parcial | `frontend/src/components/generator/LaunchReadiness.tsx:40-57,100-125` | Revisión de coste y límites |
| Gate de fidelidad configurado, motor disponible, run activo y errores de configuración bloqueantes | `frontend/src/hooks/useGenerator.ts:240-250` | Lista de preparación con razón de bloqueo |

## Resultados, calidad y trazabilidad

| Función / salida | Fuente | Lugar previsto |
|---|---|---|
| Embudo de etapas y motivos de rechazo del Cribado; reintento | `frontend/src/components/generator/LLMFunnel.tsx:22-44`; `frontend/src/components/generator/MilestoneFunnel.tsx:14-37` | Embudo con desglose |
| Mapa de nichos: familia, horizonte, tesis, salida, intentos, elegibles, representante y cobertura; estados carga/error/vacío; no ranking financiero | `frontend/src/components/generator/NicheArchive.tsx:4-47` | Mapa y detalle de nicho |
| Iteraciones: número, resultado, nombre, PnL, PF, WR, DD, trades, estancamiento, fitness, coste, latencia, tokens y acciones | `frontend/src/components/generator/LLMIterationsTable.tsx:121-134` | Tabla de iteraciones; etiquetar métricas de Cribado como aproximadas |
| Detalle: resumen, YAML, fallos, razonamiento, hipótesis, crítico y evidencia; métricas, curva y motivos de salida | `frontend/src/components/generator/LLMReasoningPanel.tsx:191-245,331-347,397-447` | Inspector de iteración |
| Transcripción: fase, intento, modelo, tokens de entrada/salida, coste, mensajes por rol, respuesta/error; carga/vacío/error | `frontend/src/components/generator/LLMTranscriptViewer.tsx:4-46` | Diálogo de conversación |
| Calidad: embudo, rechazos por capa, coste/latencia media/p50/p90, gasto e intentos con coste desconocido, fingerprints y duplicados, autoridad/binding; actualización desactualizada | `frontend/src/components/generator/LLMQualityPanel.tsx:129-152,190-225` | Panel de calidad y evidencia |
| Comparar run por ID: corpus comparable / divergente / desconocido, drift de catálogo, diferencias de generación, embudo cuando comparable, identidad de prompt, descargar Markdown; no ranking financiero | `frontend/src/components/generator/LLMQualityPanel.tsx:46-56,77-120,219-225` | Comparación descriptiva |
| Milestone: razón terminal lista corta vacía/agotada o falta de ledger; último rechazo y receipt | `frontend/src/components/generator/LLMResultsPanel.tsx:14-35` | Estado terminal y motivos |
| Detención por objetivo, máximo iteraciones, presupuesto/reserva, fallos, paciencia, parada manual o error | `frontend/src/components/generator/LLMSummaryBar.tsx:7-14` | Resumen terminal |
| Resultados: nombre, dirección, PF, WR, DD, trades, retorno/DD, estancamiento, fitness, ordenación y acciones; evidencia SCREENING separada | `frontend/src/components/generator/ResultsTable.tsx:70-85,449-521` | Lista de candidatas y filtros |
| Detalle de candidata, riesgo de búsqueda, robustez, registro de investigación, exportar manifest, guardar; validación Replay | `frontend/src/components/generator/CandidateDetailPanel.tsx:24-83`; `frontend/src/components/generator/ReplayApprovalPanel.tsx:78-86,140` | Inspector, pruebas y acciones |
| Historial por tipo y rehidratación, impedir abrir otro run LLM durante run activo | `frontend/src/components/generator/RunHistory.tsx:125-128,167-218,282-302` | Historial y selección |

## Ampliación: AUTO, cache y operaciones

| Función / salida | Fuente | Lugar previsto |
|---|---|---|
| AUTO: módulos, cantidad mínima/máxima de indicadores, dirección, timeframes y modos de mercado | `frontend/src/components/generator/ConfigPanel.tsx:1134-1254`; `frontend/src/hooks/useGenerator.ts:60-66` | Selector de modo y opciones AUTO; todavía no representado en 01 |
| AUTO: SL mínimo/máximo/paso; TP ratio o porcentaje fijo y rangos TP1/TP2; duración máxima y trailing estructura/porcentaje/breakeven | `frontend/src/components/generator/ConfigPanel.tsx:1257-1355` | Opciones AUTO; todavía no representado en 01 |
| AUTO: sizing por convergencia o fijo, porcentajes base/adicional/máximo, monto fijo; máximo de estrategias; capital, apalancamiento y filtros | `frontend/src/hooks/useGenerator.ts:75-105`; `frontend/src/components/generator/ConfigPanel.tsx:1361` | Opciones AUTO; todavía no representado en 01 |
| Cache: símbolo, días y tamaño cacheados, días de datos, rango de datos y cache, faltantes, advertencia de code hash, errores de escaneo y cobertura por rango | `frontend/src/components/generator/CachePanel.tsx:292-357,453-460` | Centro de datos; todavía no representado en 01 |
| Cache: fechas, workers, chunk days, warmup days, construcción normal o faltantes; job, progreso, duración, error, log, cancelación y reintento | `frontend/src/components/generator/CachePanel.tsx:131-135,149-181,202-223,262,370-485` | Centro de datos; todavía no representado en 01 |
| Resumen de operaciones: WR, PnL total y promedio, mejor, peor, cantidad | `frontend/src/components/generator/StrategyTradesPanel.tsx:60-86` | Detalle de candidata / operaciones; todavía no representado en 01 |
| Filtros de operaciones por PnL, dirección, régimen, salida, parcial; limpiar filtros | `frontend/src/components/generator/StrategyTradesPanel.tsx:109-198` | Detalle de operaciones; todavía no representado en 01 |
| Tabla: número, dirección, hora y precio de entrada/salida, duración, PnL neto y %, razón de salida; orden y detalle | `frontend/src/components/generator/VirtualizedTradesTable.tsx:36-45,143-191` | Tabla de operaciones; todavía no representado en 01 |
| Detalle: identificador, dirección, salida, régimen, parcial, timestamps/precios, duración, bruto, comisiones, neto y %, MFE/MAE, tamaño, leverage y convergencia | `frontend/src/components/generator/TradeDetailDrawer.tsx:116-208` | Cajón de operación; todavía no representado en 01 |
| Métricas adicionales: Sharpe, Sortino, estabilidad R², duración media, payout y período | `frontend/src/components/generator/DetailPanel.tsx:88-109` | Inspector de resultado; todavía no representado en 01 |

## Cobertura de la dirección 01 y límite de esta revisión

`01-mission-control.html` representa preparación básica, ventanas, costes, pasos, rechazo, embudo, nichos, muestra de iteraciones, transcripción, grupos de opciones avanzadas LLM y secciones para AUTO, cache y detalle de trades. Esas secciones son bocetos sin conexión, no controles completos ni prueba de cobertura exhaustiva. `02-research-workbench.html` ubica historial en el rail, resumen/iteraciones/nichos/calidad/transcripción en el centro y detalle de candidata en el inspector; sus demás controles y estados siguen pendientes. La cobertura de catálogo y novedad son ejemplos sintéticos, no una afirmación de campo API verificado.

La revisión aún no es exhaustiva: faltan campos concretos de status/iteration/coverage/novelty y trazabilidad completa del fallback; se conservan como pendientes en vez de atribuirles un contrato no verificado. Las otras dos direcciones y sus hogares concretos están pendientes.
