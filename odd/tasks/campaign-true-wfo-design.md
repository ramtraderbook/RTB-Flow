# Diseño para aprobación: true walk-forward en Campaign

Estado: **propuesta, sin implementar**. T1, S1–S4 de
`odd/tasks/campaign-true-wfo.md`. No autoriza trading ni modifica Generator.
La validación forward de cada fold queda dentro del IS de Campaign: no es el
OOS final sellado, que conserva su protección de una sola mirada.

## 1. Referencia RTB-MT5: train, selección y forward

Rutas MT5 relativas a `results/mt5-src/backend/src/rtb/`; copia observada en
`d6b4895`. Es un diseño de referencia, no evidencia de resultados en BTC.

- `walkforward/windows.py:22-50`: fechas UTC por día inclusivas. Para fold i,
  train termina en start + train_days − 1 + i×step. En rolling empieza en
  start + i×step; en anchored empieza siempre en start. Forward empieza al
  día siguiente, dura validation_days y debe terminar antes del OOS reservado.
  El generador MT5 no agrega purge/embargo entre estas ventanas.
- `walkforward/professional.py:27-41,353-444`: el selector recibe solo la
  ventana train y sus trials, no límites ni métricas forward. El plan completo
  se persiste antes de ejecutar; rechaza plan vacío o cambio de identidad.
- En el productor integrado no se optimiza una grilla nueva por fold: se corre
  Model4 para **cada punto de la shortlist staged ya congelada** dentro de ese
  train (`orchestrator/producers.py:2100-2148,2200-2270`). El pin liga hash
  del plan, hash de promoción y lista ordenada exacta; cada fold debe usarla.
- La selección del productor maximiza `net_profit` train; empate por JSON
  canónico de parámetros **descendente** por `max` en tupla. No es MAR ni la
  regla de selección de meseta (`orchestrator/producers.py:2286-2311`).
  La selección congela parámetros y hash de parámetros/recibos de todos los
  trials; luego Model4 evalúa esos mismos parámetros en la siguiente ventana
  (`orchestrator/producers.py:2312-2355`). El core acepta un selector inyectado;
  la regla citada es la del productor integrado.
- Métricas finitas y trades enteros no negativos; resultados y checkpoints
  canónicos, ligados a recibos/attempts y write-once. Recuperación verifica
  identidad, claims y evidencia antes de reutilizar, no re-despacha a ciegas
  (`walkforward/professional.py:44-59,250-316,353-444`).
- Forward con menos de 10 trades por ventana por default es INCONCLUSIVE;
  con evidencia suficiente, PASS exige suma de beneficio > 0, fracción de
  folds positivos >= 0,6 y mayor share de beneficios positivos <= 0,65;
  caso contrario FAIL (`walkforward/config.py:48-67`,
  `walkforward/professional.py:148-201`).
- `walkforward/policy.py:12-40`: el resolver true solo recomienda M15/M30/H1
  con al menos 545 + 4×182 días IS: cuatro ventanas anchored, train inicial
  545 días, forward/step 182, mínimo 10 trades, fracción 0,75 y share 0,50;
  otras temporalidades o historia insuficiente devuelven None. Temporalidad
  desconocida falla. No son defaults BTC calibrados. El resolver **classic**
  separado usa objetivos 6/5/3 según TF y mínimo 230 días por fold
  (`policy.py:12-20,43-62`); no confundir sus políticas.
- Funnel opt-in exige autoridad de selección y ganador Model4 aceptado,
  shortlist staged auténtica y autoridad profesional. Presupuesto previo:
  `n_windows × (len(shortlist)+1)` dispatches Model4; hay reservas antes del
  claim y control de presupuesto antes de preparar. Unattended se rehúsa sin
  autorización de presupuesto (`orchestrator/producers.py:2068-2128,2357-2384`).
  Ejecución interrumpida reclamada pero no comprometida exige recuperación
  autenticada; identidad distinta falla cerrado (`producers.py:2144-2194`).
- La copia es shallow: `git -C results/mt5-src diff --stat dbf753fe d6b4895 --
  backend/src/rtb/walkforward backend/src/rtb/orchestrator/producers.py` falló
  con `bad revision 'dbf753fe'`. No se pudo determinar qué cambió en el merge
  adicional; las referencias anteriores describen únicamente `d6b4895`.

## 2. Flow actual y brecha

- Campaign ejecuta WFO **fixed-param** en ambos modelos de exit, verifica el
  par antes de combinar severidad y registra `severity-v1`
  (`backend_nautilus/campaign/driver.py:1114-1152`). No pasa `--optimize` en
  el spawn (`driver.py:1971-2032`). El par actual sigue disponible sin cambios.
- `scripts/run_wfo_nautilus.py:96-100,136-154` ofrece `--optimize` standalone:
  Optuna TPE por fold sobre train, default 30 trials, y replay forward; no es
  por sí solo el pipeline Campaign propuesto ni prueba un par con el **mismo**
  ganador congelado. `backend_nautilus/analysis/wfo/optimizer.py` implementa
  esa búsqueda; no asumir que ya contabiliza el ledger de Campaign.
- Flow genera folds rolling con purge/embargo, fechas inclusivas y stride
  forward (`backend_nautilus/analysis/wfo/purged_folds.py:52-160`). La geometría
  sola no evita fuga de trades cuyo holding supera el embargo; hay que fijar
  una cota justificada y comprobar cierres, no venderlo como leak-proof.
- El reporte existente usa PnL porcentual haircut: PASS con >=2 folds forward
  positivos y mediana decay > −0,40; WARNING con >=1 y > −0,60; otro caso FAIL.
  Degeneración/no finitos y DSR incompleto rebajan; DSR <=0,6 rebaja PASS
  (`backend_nautilus/analysis/wfo/report.py:93-205`). La concentración es
  diagnóstico salvo límite explícito (`docs/CAMPAIGN_PIPELINE.md`, WFO).

## 3. Propuesta `true-wfo-v1`: opt-in, no reemplazo silencioso

- Declaración aprobada antes de ejecutar: versión, geometría, costos, pisos,
  presupuesto, modelos, plan de ejes numéricos aprobado y estrategia/YAML hash.
  Ausencia => WFO dual fijo actual. True WFO sería gate adicional dentro de IS;
  mantener el fijo obligatorio por default, no reinterpretar evidencia anterior.
- Reusar el generador y orden de la grilla congelada pre-mint, no ampliar ejes
  por fold ni usar el ganador global como prueba de robustez. Rehacer selección
  solo con información previa a cada forward. Congelar cada plan por fold antes
  del dispatch. Las ventanas deben caber dentro de IS y ser disjuntas del OOS
  reservado; exigir embargo coherente con holding y controles de cierre.
- **Autorización pendiente:** excepción 2 permite ordenar por PnL de Cribado
  puntos de optimización **pre-mint** para elegir cuáles reciben Replay. Un
  WFO post-mint por fold no está explícitamente cubierto. Requiere decisión
  nueva del owner antes de usar Cribado siquiera para ordenar allí. Sin ella,
  no ejecutar ese atajo; la alternativa compatible es Replay fresco de todos
  los puntos, sujeta a presupuesto. Nunca aprobar, rechazar ni elegir ganador
  por PnL aproximado; esto no modifica Generator.
- Si el owner autoriza el atajo acotado: por fold Cribado solo sobre train;
  usar `cribado-rank-v2` o `cribado-plateau-v1` ya aprobada y sus invariantes
  (baseline, K, fallback), exclusivamente para asignar Replays. No copiar una
  shortlist global medida con datos posteriores al forward de ese fold.
- K puntos train reciben Replay fresco **native**; gana mayor ratio finito
  `total_pnl_haircut/max_drawdown_abs` seleccionable con trades mínimos y PnL
  y DD positivos; empate exacto por orden de grilla, como optimización actual
  (`backend_nautilus/campaign/optimization_policy.py:74-120`). Sin ganador:
  FAIL solo con evidencia completa de no seleccionabilidad financiera;
  datos faltantes, inválidos o errores => INCONCLUSIVE/ENGINE_ERROR.
- Congelar el YAML ganador y su selección antes de forward. Ejecutar ese mismo
  YAML en forward con Replay fresco native y bar-close; ningún modelo vuelve
  a seleccionar. El native train seleccionado suministra el denominador decay;
  para comparar decay legacy de forma justa hace falta Replay train legacy del
  ganador: recomendado incorporarlo, no comparar contra train native.
- Para cada modelo calcular decay `(forward_pct−train_pct)/abs(train_pct)`
  solo con train positivo y finito; no escalar silenciosamente por duración:
  es comparación de porcentajes de ventanas de longitud potencialmente distinta.
  PASS recomendado: >=2 de 3 forward positivos y mediana decay > −0,40;
  WARNING y FAIL como reporte actual. Falta de métricas o muestra mínima por
  fold => INCONCLUSIVE; error técnico => ENGINE_ERROR. Preservar el tratamiento
  de DSR y advertencias, sin convertir un WARNING en PASS implícito.
- Diagnóstico de estabilidad: distancia Chebyshev normalizada por bounds
  congelados entre ganadores consecutivos, ejes constantes aportan cero;
  informar máximo y mediana. Con tres folds no hay calibración suficiente:
  default diagnóstico, sin gate. Propuesta alternativa de gate requiere umbral
  y evidencia aprobados; no interpretar igualdad como edge.
- El gate dual verifica **primero integridad de ambos**, después aplica la
  severidad existente; la versión de regla se fija. El peor modelo prevalece.
  Forward no debe sustituir OOS final ni otorgar promoción por sí mismo.

## 4. Presupuesto secuencial de referencia

Estimaciones indicadas por el owner: Rust Replay ~100 s/día reproducido;
Cribado ~20 s/punto para 30 días. No se midió aquí. Para dimensionar se usa
20 s también como supuesto conservador por punto en train de 10 días; no se
conoce su escala real. Tres folds rolling: train efectivo 10 días, forward 5,
K Replay train native y 2 forward (ambos exit models), por fold.

| Grilla | K | Cribado 3 folds | Replay train native | Replay forward dual | Total |
|---:|---:|---:|---:|---:|---:|
| 25 | 2 | 0,42 h | 1,67 h | 0,83 h | 2,92 h |
| 25 | 3 | 0,42 h | 2,50 h | 0,83 h | 3,75 h |
| 50 | 2 | 0,83 h | 1,67 h | 0,83 h | 3,33 h |
| 50 | 3 | 0,83 h | 2,50 h | 0,83 h | 4,17 h |
| 100 | 2 | 1,67 h | 1,67 h | 0,83 h | 4,17 h |
| 100 | 3 | 1,67 h | 2,50 h | 0,83 h | 5,00 h |

Sumar para decay legacy comparable **3 × 10 × 100 s = 0,83 h** en cada
fila: rango 3,75–5,83 h. Fórmula general: `3×(N×20 + K×10×100 +
2×5×100 + 10×100)` segundos. Sin Cribado, reemplazar N×20 + K×10×100
por N×10×100: 25 puntos ya cuestan ~22,5 h con dual forward y train legacy.
No se duplican trials por el par de modelos, pero sí su costo computacional.

Recomendación inicial: N<=50, K=2, 3 folds, 10/5 días efectivos, presupuesto
máximo de etapa 5 h más margen real medido; preflight sumar tiempos y límites
explícitos de todas las demás etapas antes de admitir objetivo campaña <12 h.
Las demás etapas, arranque, I/O, warmup, volatilidad, retries y concurrencia no
están medidas aquí: no se garantiza ese objetivo ni se excluyen días warmup de
los costos reales. Rechazar antes del dispatch si el total reservado lo supera;
medir antes de fijar defaults de producción. Sin autorización Cribado usar un
plan Replay de grilla menor expresamente aprobado o no activar la etapa.

## 5. Evidencia, recuperación y costo de búsqueda

- Esquema versionado: campaign/candidate/YAML y plan de ejes hashes; política,
  fechas y geometría, costos, identidad engine/datos, versiones y presupuesto;
  por fold: plan completo, dispatch/claim, evidencia Cribado técnica si se
  autoriza, shortlist y razones, recibos Replay train, ganador y YAML congelado,
  train legacy, ambos forward, métricas y verdicts ligados por hash.
- Checkpoints append-only/write-once: plan, cada dispatch antes del spawn,
  selección, cada validación y resultado final. Reusar solo bytes y recibos
  autenticados con toda identidad coincidente. Claim incierto exige demostrar
  que el proceso terminó y recuperar salida autenticada; no redespachar ni
  asumir que un timeout mató al hijo. Versiones o hashes distintos fallan
  cerrado; cambio de política exige nuevo plan, nunca mutación histórica.
- Reporting reabre todos los bytes y rederiva geometría, shortlist, selección,
  parámetros, métricas y verdicts. Verifica primero ambos modelos y sus
  bindings, aun cuando uno ya tenga FAIL; después aplica severidad versionada
  `severity-v1` compatible con el par actual. Falta, alteración, contradicción
  o versión desconocida => rechazo técnico, no FAIL financiero ni promoción.
  Mantener verificables artefactos fixed-param históricos sin migrarlos.
- Extender el ledger actual (`backend_nautilus/campaign/search_cost.py:33-84`)
  para incluir **cada configuración despachada por fold**, incluso fallida o
  interrumpida, antes del spawn y recuperable tras crash. Ventana train forma
  parte de identidad; retries idénticos completos se fusionan, evidencia
  incompleta cuenta conservadoramente, y el par de exit models no agrega un
  trial por sí solo. No prometer que el ledger actual ya consume estos eventos.
  Sensibilidad/DSR debe usar al menos el ledger actualizado; no sustituirlo por
  el DSR standalone de Optuna. Configuraciones correlacionadas limitan la
  interpretación estadística; costo contable no prueba independencia.

## 6. Superficies propuestas para implementación posterior

Sujetas a aprobación y a que el análisis de implementación confirme rutas:

- `backend_nautilus/campaign/driver.py`, `stage_runs.py`, `reporting.py`:
  ejecución dual, claims, recuperación y rederivación; `search_cost.py`: ledger.
- `backend_nautilus/campaign/optimization_policy.py`, `plateau.py`: reutilizar
  selección y verificación; cambios solo si hacen falta para ventanas por fold.
- `backend_nautilus/campaign/authoring.py`, `store.py`, `contracts.py`: pin,
  persistencia y contrato de etapa; `scripts/run_campaign.py`: declaración CLI.
- Nuevo `backend_nautilus/campaign/true_wfo.py`: plan y política versionada;
  `scripts/run_wfo_nautilus.py` y `backend_nautilus/analysis/wfo/` para adaptar
  geometría/reporte si su interfaz existente no alcanza.
- Tests: `backend_nautilus/tests/test_campaign_true_wfo.py`,
  `test_campaign_search_cost.py`, `test_campaign_reporting.py`,
  `test_campaign_stage_runs.py` y `test_wfo_folds.py` bajo esa misma carpeta;
  confirmar nombres existentes antes de implementar. Documentar en
  `docs/CAMPAIGN_PIPELINE.md`, `docs/CAMPAIGN_OPERATOR_RUNBOOK.md`; actualizar
  `CLAUDE.md` solo si cambia el contrato operativo.

Ninguna ruta propuesta pertenece a los directorios ni archivos hasheados
listados en `CLAUDE.md`, sección Superficie de invalidación. No tocar
`BacktestConfig`, `CACHE_SCHEMA_VERSION`, actores, `engine_runner.py` ni los
artefactos nativos. Si aparece una dependencia de superficie hasheada, parar:
esta aprobación de diseño no autoriza invalidar cache.

## 7. Pruebas y documentación

- RED público: opt-in y default fijo preservado; geometría inclusive,
  purge/embargo, límites IS/OOS, cierre de posiciones y ausencia de fuga.
- Grilla congelada, baseline, shortlist autorizada y fallback; sin autorización
  no se despacha Cribado. Empate Replay, sin ganador, métricas inválidas,
  trades insuficientes y ganador idéntico en ambos forward.
- Fronteras exactas de decay y rentabilidad, ambos modelos y estabilidad;
  integrity-first incluso con FAIL financiero, severidad y versiones históricas.
- Tamper de plan/recibo/YAML/modelo, selección o forward; interrupciones antes
  y después de claim, recuperación autenticada e identidad cambiada; ningún
  retry incierto duplica trabajo o consume OOS.
- Ledger por fold, fallo, crash, retry idéntico y dual; DSR no inferior al
  ledger. Preflight de presupuesto antes de cualquier dispatch. Determinismo.
- Docs: autoridad de Cribado, geometría y ejemplos, costo, recuperación,
  schemas, coexistencia fixed/true, límites estadísticos y OOS sellado.

## 8. Decisiones para el owner

1. ¿Autorizar excepción específica para ordenar por Cribado dentro de cada
   train post-mint? Recomendado: sí, solo asignación de Replay, sin aprobación
   ni ganador Cribado; hasta entonces no usarlo.
2. ¿Coexistencia? Recomendado: opt-in adicional; fixed dual sigue obligatorio.
3. ¿Espacio y shortlist? Recomendado: ejes congelados aprobados; política ya
   aprobada por campaña, K=2 y baseline; sin mirar resultados futuros.
4. ¿Selección y modelos? Recomendado: ratio Replay native con desempate por
   grilla; un único ganador, forward dual y train legacy para decay comparable.
5. ¿Geometría y muestra? Recomendado: 3 rolling, train 10/forward 5 días como
   piloto presupuestario, embargo justificado por holding; mínimo 10 trades
   forward por fold como hipótesis explícita, no umbral BTC validado.
6. ¿Verdict y estabilidad? Recomendado: umbrales Flow actuales por modelo,
   insuficiencia INCONCLUSIVE; estabilidad solo diagnóstico hasta calibración.
7. ¿Presupuesto? Recomendado: <=50 puntos, K=2, etapa <=5 h estimadas y
   preflight global <12 h con medición y margen; sin promesa de cumplimiento.
8. ¿Resolver por timeframe? Recomendado: sin defaults automáticos BTC hasta
   medir historia y costos; MT5 es referencia, no trasladar 545/182 a Flow.
