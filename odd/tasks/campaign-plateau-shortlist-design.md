# Diseño para aprobación: shortlist por meseta de Cribado

Estado: **propuesta, sin implementar**. Alcance: T1, S1–S4 de
`odd/tasks/campaign-plateau-shortlist.md`. No cambia Generator ni los gates
posteriores, no certifica edge ni autoriza trading.

## 1. Punto de partida en Flow

- La optimización opcional es **pre-mint y solo IS**. Cribado evalúa todos
  los puntos; conserva para selección los de actividad suficiente y PnL
  aproximado positivo (`backend_nautilus/campaign/optimization_policy.py:38-55`,
  `scripts/run_campaign_optimization.py:111-119`).
- `cribado-rank-v2` reserva `p0000` y completa hasta K con supervivientes por
  PnL aproximado descendente, empate por orden de grilla; devuelve la lista en
  orden de grilla (`backend_nautilus/campaign/optimization_policy.py:58-89`).
- Cada seleccionado corre Replay fresco `nautilus_trade_fill`; gana el mayor
  `total_pnl_haircut / max_drawdown_abs` seleccionable, empate por orden de
  grilla. Sin resultado seleccionable se distingue FAIL de INCONCLUSIVE
  (`backend_nautilus/campaign/optimization_policy.py:92-120`,
  `scripts/run_campaign_optimization.py:120-130`).
- Defaults: `max_points=100`, `shortlist_k=3`, `min_trades=10`; nuevas
  aprobaciones permiten K=2 o 3. La grilla admite hasta 2.000 puntos
  (`backend_nautilus/campaign/optimization_policy.py:20-36`).
- El Replay pre-mint del wrapper es **uno por finalista**, no un par dual;
  el Replay y WFO posteriores del candidato requieren ambos modelos de exit
  (`scripts/run_campaign_optimization.py:72-80,120-130`, `CLAUDE.md`,
  sección Limitaciones Conocidas). No sumar ese par a cada punto pre-mint.

La excepción del owner permite usar PnL aproximado **solo para ordenar qué
puntos de la grilla reciben Replay fresco**. No es evidencia de rendimiento,
no aprueba ni rechaza estrategias, no decide ganador y no se aplica al LLM
Generator. Los registros numéricos existentes y propuestos son insumos técnicos
acotados de auditoría de selección, no métricas de rendimiento promocionales.

## 2. Referencia RTB-MT5 y adaptación

Rutas MT5 relativas a `results/mt5-src/backend/src/rtb/optimization/`.

- `grid.py:1-20,79-85`: producto cartesiano determinista, ejes en orden
  declarado y offsets ascendentes; sin baseline en posición especial.
  `config.py:41-68,241-247`: default 100, techo 2.000, K=3, mínimo K=1,
  quantum 0,000001; configuración legacy con radio 1.
- `objective.py:1-18,46-60`: selección con backtest terminal y objetivo
  `net_profit/max_drawdown`; requiere trades mínimos, PnL y DD positivos y
  cociente finito. No equivale al PnL aproximado de Cribado.
- `promotion.py:64-123`, variante `zone-median-v2`: valida el input,
  normaliza cada coordenada `(valor−mín)/(máx−mín)` usando bounds congelados;
  usa fracciones exactas para distancia euclídea. Vecindad incluye el centro
  y solo puntos seleccionables con distancia <= 0,5. Mediana del objetivo,
  mitad de los dos centrales cuando corresponde, cuantizada half-even;
  también conserva el peor. Un centro tiene soporte si hay otro punto en zona.
- Orden inicial: mediana descendente, objetivo propio descendente, JSON
  canónico de parámetros ascendente; el primero con soporte gana, o el mejor
  disponible si no existe. Luego, si su objetivo es positivo, limita restantes
  a objetivo >= 50% del primero y elige sucesivamente la mayor distancia
  mínima a los seleccionados, desempate por el mismo orden. Si no alcanza
  `minimum_k`, falla cerrado (`promotion.py:86-123`). Radio y floor v2 son
  0,5 (`config.py:297-304,402-415`). Esto no es un umbral de fracción de
  vecinos rentables: el soporte MT5 es existencia de otro seleccionable.
- MT5 usa screening terminal y revalida finalistas con Model4; no importar
  ese resultado como aprobación de Flow (`odd/tasks/rtb-mt5-pipeline-gap.md`,
  P1 vecindario). Adoptar bounds congelados, medianas y diversidad; **no**
  copiar objective MAR sobre Cribado, floor 50%, fallo mínimo K ni distancia
  euclídea 0,5 como constantes presumidamente calibradas para BTC. Flow
  conserva baseline, fallback y su Replay decisivo.

## 3. Política propuesta `cribado-plateau-v1`

### Declaración y entradas

- Opt-in en el JSON de `approve-parameters`:
  `{"optimization":{"parameters":{...},"shortlist_policy":"cribado-plateau-v1"}}`.
  La omisión conserva `cribado-rank-v2`. Defaults de K y max_points sin cambio.
  Validar y congelar la declaración **antes** de lanzar cualquier punto.
- Entrada: grilla completa ordenada, parámetros y resultados Cribado de
  **todos** los puntos, incluidos descartados por actividad o PnL; misma
  ventana IS y configuración. Cada resultado debe ser válido, finito y ligado
  al punto. Un resultado faltante, inválido o incompleto no es un vecino
  perdedor: la selección queda inconclusa y requiere recuperación.
- Reutilizar el predicado actual `prefilter`: activo significa
  `total_trades >= min_trades`; positivo significa PnL de selección > 0.
  Solo puntos que satisfacen ambos pueden ser centros distintos de `p0000`.

### Geometría

- Congelar por eje los valores efectivamente generados por el plan, sus bounds
  mínimos/máximos y el orden del eje. Para ejes numéricos usar
  `x=(valor−mín)/(máx−mín)`; entero y real siguen exactamente la misma regla.
  Eje constante: coordenada 0 y contribución 0 a toda distancia; nunca dividir
  por cero. Valores fuera del plan, duplicados ambiguos o no finitos: error.
- El generador actual declara ejes numéricos con `step` y `n_steps`; no crear
  soporte categórico implícito. Rechazar categóricos/bool antes del dispatch;
  si se incorporan en el futuro requieren una política versionada explícita,
  nunca asignarles un orden numérico arbitrario.
- Radio default: **un paso de grilla por eje**, métrica Chebyshev en índices
  de valores ordenados: `max(abs(i_a−i_b)) <= 1`, inclusivo, centro incluido.
  Es equivalente a umbrales por eje de un paso normalizado para grilla regular;
  evita que la escala de cada parámetro o el número de ejes oculten vecinos
  inmediatos. A diferencia del radio euclídeo 0,5 de MT5, incorpora diagonales;
  el owner debe aprobar esta elección. Declarar radio entero 1 en v1.
- Distancia para diversidad: Chebyshev normalizada en coordenadas x,
  incluyendo solo ejes no constantes; distancia mínima default **0,25**,
  inclusiva (`>=`). Comparar contra todos los ya elegidos, incluida baseline.
  Con todos los ejes constantes, distancia 0; no inventar diversidad.
  Usar aritmética decimal/racional exacta y comparación inclusiva fijada en
  la versión; medianas pares = promedio exacto de centrales, sin redondeo
  dependiente de plataforma. Input canónico numérico y salida decimal canónica.

### Soporte, score y selección

- Para cada punto, el denominador es el número de puntos de la grilla dentro
  de su vecindad, incluidos el centro y puntos descartados. Numerador: vecinos
  activos y con PnL > 0. Soporte = numerador/denominador; comparar fracciones
  exactas. El score es la mediana del PnL de **todos** los vecinos válidos,
  incluidos inactivos y negativos. PnL cero o negativo cuenta como no positivo.
- Centro de meseta: pasa prefilter, tiene al menos otro vecino en la grilla y
  soporte >= **0,5**. El centro cuenta en soporte y mediana; exige un vecino
  adicional para que un singleton no se llame meseta. Fronteras usan solo los
  puntos existentes, no vecinos imaginarios.
- Orden candidatos: soporte descendente, mediana descendente, PnL propio
  descendente, índice original ascendente. Estos números solo ordenan la
  asignación de Replays; no son gate financiero ni evidencia de performance.
- Inicializar shortlist con `p0000` siempre, aun si no pasa prefilter. Recorrer
  candidatos en ese orden y añadir los que cumplan distancia mínima frente a
  todos los ya elegidos, hasta K. Registrar orden de decisión y lista final en
  orden de grilla, coherente con la ejecución/verificación actual.
- Si **no existe ningún centro** elegible de meseta aparte de baseline,
  aplicar exactamente `cribado-rank-v2`, registrar `fallback=no_plateau` y sus
  razones. Si hay centros pero la distancia deja lugares vacíos, no relajarla
  silenciosamente: terminar con menos de K y registrar `diversity_exhausted`.
  Baseline puede ser el único Replay; K es techo, no garantía.

## 4. Ganador y límites de autoridad

Recomendación: no tocar el criterio existente: Replay fresco seleccionable
con mayor ratio `total_pnl_haircut/max_drawdown_abs`; empate exacto por orden
original. Opción alternativa solicitada: desempatar ratios dentro de una
 tolerancia declarada usando soporte Cribado. **No se recomienda ni se
implementa bajo S4**: haría que Cribado decida el ganador, incluso cuando el
ratio Replay es distinto. Solo podría considerarse tras una autorización
explícita del owner que modifique esa restricción; documentar tolerancia no
la vuelve compatible. Alternativa compatible: desempatar por orden de grilla
como hoy, sin tolerancia financiera.

## 5. Artefacto, integridad y resume

- Extender `optimization.json` con versión de política y esquema; parámetros
  efectivos congelados (radio, métrica, distancia, soporte, K y bounds/ejes),
  digest del plan, YAML base, identidad Replay y digest de declaración canónica.
- Para cada point_id, almacenar soporte como numerador/denominador, mediana
  decimal canónica y estado de centro; conservar hashes de métricas y YAML.
  Añadir shortlist en orden de grilla, orden de decisión y razones explícitas
  (`baseline`, `plateau`, `no_plateau`/fallback, `diversity_exhausted`).
  Los valores Cribado son diagnóstico interno de selección, no evidencia de
  rendimiento; no publicarlos como PnL validado ni promoverlos al reporte
  financiero. El artefacto actual ya liga PnL de selección a métricas.
- Reporting debe reabrir bytes ligados por hash de **todos** los puntos,
  verificar clase/contexto/economía, reconstruir plan y bounds, recomputar
  vecindades, soporte, mediana, distancias, fallback, shortlist, Replay y
  ganador. Comparar hashes y valores; falta, alteración, versión desconocida
  o discrepancia => INCONCLUSIVE/fail-closed. No confiar solo en campos
  declarados; jamás usar OOS para selección.
- Preservar verificación histórica: ausencia de política significa la regla
  legacy de orden de grilla; `cribado-rank-v2` conserva su semántica y
  declaraciones viejas su forma exacta. No reescribir artefactos viejos.
  Para v1, ligar configuración de política y versión al checkpoint de
  selección. Reusar mediciones Cribado/Replay previas únicamente si sus
  bindings de plan, ventana, economía, YAML, identidad y hashes coinciden;
  ante cambio de política recomputar selección, no reutilizar una shortlist
  congelada de otra política. En caso ambiguo detener, no migrar en silencio.

## 6. DSR y costo de búsqueda

No cambiar identidad ni reglas del ledger. Registrar cada dispatch antes del
spawn, incluso interrumpido o fallido; cada punto despachado se contabiliza
con las reglas vigentes. Las identidades completas equivalentes/retries se
fusionan, y el par de exit models no agrega trials por sí mismo; no afirmar
que cada proceso implica un trial distinto (`scripts/run_campaign_optimization.py:97-105`,
`backend_nautilus/campaign/search_cost.py:34-79,105-145`).

## 7. Presupuesto orientativo, no benchmark nuevo

Base indicada: Rust Replay ~100 s/día reproducido, medición 2026-12-09;
30 días IS => ~3.000 s = 50 min por Replay. No incluye arranque, I/O,
variación de mercado, reintentos, concurrencia ni etapas posteriores. No se
midió un Cribado por punto: no hay timing individual comprobado en el alcance
leído de `results/e2e-post-wfo/results/_campaign_jobs`. Sea **C** segundos por
punto para una medición local futura; no inventar un valor de C.

| Grilla | K | Cribado secuencial | Replay pre-mint | Total pre-mint estimado |
|---:|---:|---:|---:|---:|
| 50 | 2 | 50 C s | 6.000 s (100 min) | 100 min + 50 C s |
| 50 | 3 | 50 C s | 9.000 s (150 min) | 150 min + 50 C s |
| 100 | 2 | 100 C s | 6.000 s (100 min) | 100 min + 100 C s |
| 100 | 3 | 100 C s | 9.000 s (150 min) | 150 min + 100 C s |

Son máximos de K Replays si hay suficientes centros/supervivientes. Después
sumar, donde aplique, Replay dual del candidato minted: 2 × 30 × 100 =
6.000 s (~100 min); WFO dual depende de la suma real de días por fold y no
se estima con 30 días fijos. OAT, escenarios, latencia y OOS son adicionales.
No aplicar x2 a Cribado ni al wrapper pre-mint actual. El timeout debe tener
margen y respetar los presupuestos existentes del runbook.

## 8. Superficie propuesta y gate de hash

Candidatos de implementación, sujetos a revisión al aprobar T2:

- `backend_nautilus/campaign/optimization_policy.py`: declaración, algoritmo,
  validación y rederivación versionadas.
- `scripts/run_campaign_optimization.py`: selección, checkpoint y artefacto.
- `backend_nautilus/campaign/authoring.py`: solo si el paso de aprobación
  necesita propagar o preservar la nueva declaración.
- `backend_nautilus/campaign/reporting.py`: solo si necesita proyección o
  rechazo explícito adicional; ya invoca el verificador de política.
- `backend_nautilus/tests/test_campaign_optimization_policy.py`,
  `backend_nautilus/tests/test_campaign_optimization_wrapper.py`,
  `backend_nautilus/tests/test_campaign_optimization_integration.py`: pruebas.
- `docs/CAMPAIGN_PIPELINE.md`, `docs/CAMPAIGN_OPERATOR_RUNBOOK.md`: contrato
  y operación. `CLAUDE.md` solo si el owner decide actualizar la descripción
  del comportamiento, no la lista de hash.

Ninguna de estas rutas figura en los directorios o archivos hasheados de
`CLAUDE.md`, sección Superficie de invalidación. No editar `BacktestConfig`,
`CACHE_SCHEMA_VERSION`, actores, `engine_runner.py` ni demás superficies
hasheadas. Si implementación exige otra ruta, detener y revisar antes de
editar; autorización de este diseño no habilita invalidación del cache.
`search_cost.py` se consulta, no se propone cambiarlo.

## 9. Plan de pruebas y documentación

- RED público: opt-in, límites inclusivos de radio/soporte/distancia, bordes y
  esquinas, diagonal Chebyshev, vecinos negativos/inactivos y mediana par;
  grilla completa con hueco o dato inválido debe fallar cerrado.
- Una dimensión, ejes constantes y todos constantes, enteros, negativos,
  categóricos/bool rechazados; fracciones exactas y empate por orden de grilla.
- Sin meseta: fallback exacto v2 y razón; baseline descartada aun incluida;
  diversidad agotada sin completar a fuerza; K=2/3 y max_points=100.
- Verificar que mejor ratio Replay gana aunque otro tenga más soporte; igualdad
  exacta por orden; sin Replay válido no hay promoción por Cribado.
- Repetición determinista, manipulación de bounds, resultados, hashes, razones,
  versión o shortlist => rechazo; resume con interrupción y cambio de política;
  artefactos legacy y v2 permanecen verificables. Verificar conteo de dispatch,
  retry idéntico y dual exit sin inflación artificial del DSR.
- Actualizar los dos docs operativos: campo opt-in, significado de diagnóstico,
  fallback, presupuesto, recuperación y prohibición de promoción Cribado.
  No alterar documentación de Generator para atribuirle esta excepción.

## 10. Decisiones para el owner

1. ¿Activación? Recomendada: opt-in explícito; default sigue `cribado-rank-v2`.
2. ¿Vecindad? Recomendada: Chebyshev un paso por eje, centro incluido; no
   importar radio euclídeo MT5 0,5 sin calibración.
3. ¿Soporte y score? Recomendado: >=0,5, al menos un vecino adicional;
   mediana de todos los vecinos, incluso descartados; orden soporte/mediana.
4. ¿Diversidad? Recomendada: distancia Chebyshev normalizada >=0,25 frente
   a todos, baseline incluida; lista corta si se agotan candidatos diversos.
5. ¿Sin meseta? Recomendado: fallback explícito v2; K=3 y max_points=100.
6. ¿Ganador y tolerancia? Recomendado: solo ratio Replay, empate exacto por
   orden de grilla; cualquier tie-break con Cribado requiere cambiar S4.
7. ¿Persistencia? Recomendada: datos técnicos de selección ligados por hash,
   auditables pero excluidos de evidencia de rendimiento y reportes financieros.
8. ¿Presupuesto? Recomendado: medir C localmente antes de dimensionar timeouts;
   K=2 si el tiempo manda, K=3 para más cobertura, sin prometer speedup.
