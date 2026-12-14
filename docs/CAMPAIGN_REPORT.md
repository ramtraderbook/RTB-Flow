# Informe por evaluación

Abrí **Informe completo** desde Ejecuciones, Resultados o Biblioteca:
`/campaigns/:campaignId/candidates/:candidateId/report`. La evidencia pertenece
al candidato y a su YAML, no a todas las evaluaciones de la estrategia.
Es diagnóstico de solo lectura, nunca promoción ni armado de órdenes.

## Fuentes y paneles

Las lecturas independientes bajo `/api/campaigns/{campaign_id}/candidates/{candidate_id}`
son `/report` (estado y etapas), `/run-report` (run, política y observabilidad),
`/performance` (rendimiento) y `/transitions` (historial). **Actualizar informe**
repite las lecturas, sin polling ni ejecución. Un error no oculta las otras lecturas.

- Resumen y rendimiento: Replay IS verificado, KPIs, balance/equity, métricas,
  desgloses, ejecución y operaciones cuando hay evidencia disponible. Los
  artefactos con solo hash verificado no se presentan como vinculados al Replay.
  Las métricas IS de `/run-report` son del último Smoke, no del Replay.
- Walk-forward: verdict dual native/legacy y folds disponibles. True WFO muestra
  por fold `train_selection_verdict`, punto elegido, métricas train por modelo y
  resultados forward; el verdict forward es agregado, no un verdict por fold.
  Una ejecución parcial declara dónde se detuvo.
- Sensibilidad: criterios, DSR/PBO diagnóstico, puntos OAT y estrés disponibles;
  optimización y su selección aparecen en el detalle de etapas. El costo de
  búsqueda y DSR distinguen selección de validación y su alcance es esta base.
- Monte Carlo: configuración, percentiles y diagnóstico IID por modelo; muestra
  `funding_stress` aplicado o no aplicado y su motivo, sin inferir exposición.
- Escenarios, latencia y OOS: evidencia disponible en rendimiento o etapas;
  OOS muestra estado y métricas publicadas, nunca fechas reservadas.
- Política WFO: geometría y sello verificado, o `unsealed_legacy` si corresponde.
  Eventos y alertas de observabilidad son lecturas diagnósticas; las alertas se
  calculan al consultar y no cambian estados ni reinician procesos. Una base
  anterior a eventos se señala explícitamente.

`CampaignReportPage.tsx` compone `PerformanceReport`, `TrueWfoPanel`,
`WfoPolicyPanel`, `MonteCarloPanel`, `ObservabilityPanel` y `StageInsights`,
más estado, run y transiciones desplegables. Las etapas distinguen evidencia
re-verificada de evidencia sin re-verificar; ausencia no significa cero ni PASS.

## Integridad y límites

La API rehúsa evidencia inconsistente o redacción fallida (409); identidad
incompatible con la URL también se rehúsa en la UI. Schema ausente o incompleto
produce 503, sin migración desde la lectura. Los artefactos y enlaces verificables
se vuelven a comprobar; no se fabrican folds, curvas ni distribuciones faltantes.
Un rechazo temprano no implica que las etapas posteriores corrieron. El informe
muestra el estado actual, no reconstruye un intento histórico. La ventana OOS
reservada permanece oculta. Nada de esto habilita paper, testnet ni real.
