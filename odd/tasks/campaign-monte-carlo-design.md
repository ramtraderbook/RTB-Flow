# Diseño para aprobación: Monte Carlo de Campaign para perps

Estado: **propuesta, sin implementar**. T1, S1–S4 de
`odd/tasks/campaign-monte-carlo.md`. Motor primero; informe/UI después.
No certifica edge ni autoriza paper, testnet o capital real.

## 1. Referencia RTB-MT5 observada

Rutas relativas a `results/mt5-src/backend/src/rtb/`; referencia de diseño,
no calibración BTC. `robustness/engine.py:110-115,177-211` exige seed
resuelto y usa PCG64. Orden configurable default **cost → reorder → bootstrap
→ dropout**; validación exige cost antes de reorder/bootstrap
(`robustness/config.py:264-271,375-402`). Todas las transformaciones están
combinadas en cada simulación, no son cuatro informes independientes.

- Cost resta por trade `per_trade_cost + Uniform(0, slippage_max)`; reorder
  permuta sin reemplazo; bootstrap remuestrea con reemplazo a longitud T;
  dropout anula cada trade independientemente. Un mask acompaña la secuencia:
  el trade omitido no rompe racha perdedora ni integra el denominador de
  expectancy (`robustness/engine.py:16-41,310-348,375-485`).
- Curva = capital inicial + suma acumulada, incluido capital inicial como
  primer pico; DD = pico − equity en dinero; ruina = mínimo equity <= umbral
  del capital inicial. Percentiles con interpolación `linear`: DD P50/80/90/95,
  profit P10/50/90, racha P50/90 y expectancy P2,5/50/97,5
  (`robustness/engine.py:42-52,88-96,488-542`).
- Defaults: 1.000 simulaciones, dropout 0,10, costo fijo y slippage 0,
  ruina al 50% de balance restante, balance fallback 10.000, mínimo 30
  trades, seed None pero obligatorio al ejecutar; `risk_of_ruin_ceiling`,
  policy y cost stress opcionales (`robustness/config.py:375-402`).
  Tope de simulaciones 100.000 (`config.py:65`).
- Policy v1 no tiene defaults operativos: `version`, `max_drawdown_pct`,
  `drawdown_percentile` (50/80/90/95), `min_profit_p10_pct`, `ruin_enabled`,
  `ruin_critical_loss_pct`, `ruin_max_frequency_pct`; los dos últimos son
  null si ruina está desactivada. Porcentajes sobre capital inicial, umbrales
  validados (`robustness/config.py:287-350`). El umbral del engine debe ser
  coherente con la pérdida crítica declarada (`config.py:239-252`).
- Criterio legacy MT5: DD real <= DD P90; techo ruina solo por opt-in.
  Policy declarada reemplaza ese criterio por presupuesto DD, piso P10 y,
  si habilitado, techo de frecuencia de ruina
  (`campaign/montecarlo_gate.py:264-282,289-327`). Es posterior a sensibilidad:
  `SENSITIVITY_PASSED → MONTE_CARLO_PASSED | CANDIDATE_REJECTED`
  (`campaign/montecarlo_gate.py:1-14`). No trasladar el criterio legacy como
  presupuesto absoluto: comparar DD real con su distribución no limita riesgo.
- Cost stress v1 declara moneda, rangos extra de spread y swap por lote/noche,
  reloj broker, cutoff, multiplicadores semanales, vigencia, fuente y fecha de
  observación (`robustness/costs.py:147-172`). Se liga exposición por trade,
  conversión y cobertura; estrés usa stream separado del RNG de resampling
  (`costs.py:442-470,508-563`, `engine.py:350-373`). Es adicional, no costo
  total. **No copiar swap ni spread FX a perps.**
- Gate liga trades, baseline y configuración persistida y reejecuta agregados
  antes de aceptar evidencia; exige ownership, límites y escritura atómica
  (`campaign/montecarlo_gate.py:36-98`). Preservar versiones y seed: igualdad
  byte a byte solo dentro de versión NumPy fijada (`engine.py:1-14`).

## 2. Flow actual y brecha

- Orden actual: Replay dual → WFO dual → sensibilidad → escenarios → latencia
  → OOS (`backend_nautilus/campaign/driver.py:343-347`). Sensibilidad consume
  recibo Familia A ligado a YAML y ventana IS y gatea solo DSR; MC, bootstrap
  y PBO existentes son diagnósticos (`campaign/gates/analysis_gates.py:364-445`).
- `backend_nautilus/analysis/stats/montecarlo.py:55-86,90-180` tiene stress
  paths separados y permutación de orden con p-value de DD observado, no una
  política de riesgo conjunta. No confundir ese p-value con probabilidad de
  edge ni con el nuevo gate. `analysis/stats/bootstrap.py` advierte que i.i.d.
  elimina autocorrelación; `analysis/runner.py` y `scripts/run_robustness.py`
  producen Familia A sobre artefactos, con retornos netos de haircut.
- Los parámetros de stress de escenarios no quedan persistidos completamente
  según `docs/CAMPAIGN_PIPELINE.md`; no se debe inferir de ellos una política
  MC. Ningún input financiero puede venir de Cribado; el OOS es una mirada
  reservada y no puede alimentar la preparación ni el gate IS.

## 3. Motor propuesto `campaign-mc-v1`

Consumir por separado trades autenticados de **ambos Replay frescos IS**, native
intrabar y legacy bar-close, del mismo candidato/YAML y ventana. El gate dual
adopta el peor resultado: los modelos tienen fills distintos y Campaign exige
ambos; no mezclar trades ni seleccionar el más favorable. Reutilizar artefactos
Replay ya ligados, sin replays extra; verificar que contienen cada dato preciso
antes de habilitar stress. Si falta, INCONCLUSIVE técnico, nunca fabricar datos.

- Input canónico ordenado y versionado por trade/leg: tiempos UTC, side,
  cantidad, precios, fee maker/taker realmente identificable, haircut/slippage,
  funding ya devengado y exposición por settlement, más capital inicial.
  Verificar desde productor real qué campos existen: no asumir que `trades.json`
  contiene legs, timestamp o notional por cada parcial/ventana de funding.
  Persistir evidencia adicional derivable solo si el Replay ya la emite; si no,
  se necesita decisión y trabajo separado, no reconstrucción especulativa.
- Base = PnL neto menos haircut ya aplicado, incluida financiación modelada;
  nunca restar dos veces. Congelar fórmula, moneda USDT, tamaño de posición,
  política de parcial y orden de cierre; curva de capital aditiva, sin
  recomputar sizing, señales ni liquidation. DD en USDT y % del capital inicial
  para política (también reportar DD relativo al pico como diagnóstico separado).
- Secuencia fijada cost → permutación → bootstrap T con reemplazo → dropout
  Bernoulli; máscara transportada con índices. Dropout es paso plano en equity
  y excluido de racha y expectancy; definir muestra totalmente vacía sin NaN.
  Guardar por método configuración, orden y stream RNG. Una permutación sola
  no cambia profit final; bootstrap i.i.d. rompe dependencia temporal.
- Block bootstrap: **no agregar ahora**; declarar la limitación serial y no
  interpretar intervalo i.i.d. como garantía conservadora. Requiere selección
  y validación de longitud de bloque en decisión separada.
- Stress adicional, explícito y acotado: shocks adversos declarados por leg
  y tipo maker/taker, aplicados al notional de ejecución; slippage extra por leg
  sobre el notional sin repetir haircut base. Persistir rangos, distribución,
  unidades, fuente, vigencia y modelo de aplicación. Sin datos reales no
  inventar bps calibrados; operador declara supuestos o no se habilita el gate.
- Funding: tabla histórica autenticada y hash, reglas UTC 00/08/16, lado,
  notional y cantidad remanente en cada cruce; usar el mismo proxy de mark y
  tratamiento de boundary/partial del Replay. Shock de tasa adicional firmado
  y adverso para la posición, por ventana efectivamente mantenida, sobre el
  funding base ya contabilizado; persistir tabla, cobertura y supuestos. No
  inferir exposición intrabar desde timestamps de entrada/salida si no prueba
  cantidades y precios de settlement. Sin tabla/cobertura/datos suficientes:
  INCONCLUSIVE; funding no modelado no equivale a cero. Perps 24/7, sin swap FX.
- Reportar por modelo DD P50/80/90/95, profit P10/50/90, probabilidad de
  tocar piso crítico durante el camino, racha perdedora P50/P90 y distribución
  de expectancy P2,5/50/97,5. Es intervalo de simulación condicional a trades
  observados, no CI válido de edge ni pronóstico de drawdown real.

## 4. Gate y política declarada

Propuesta: `monte_carlo` **después de sensibilidad y antes de escenarios,
latencia y OOS**. Orden completo conserva WFO antes de sensibilidad. OOS no
se abre para preparar ni repetir MC. Las campañas existentes sin declaración
conservan su ladder; recomendar **opt-in** para campañas nuevas, no cambiar
silenciosamente la semántica histórica. La obligatoriedad es decisión del owner.

Declaración inmutable antes de correr: schema/rule version, seed, ventana IS,
identidades de modelos y costos, n, métodos, dropout, mínimo de trades y policy:
percentil DD elegido, presupuesto máximo DD como % de capital inicial, piso
P10 de profit como % de capital inicial y, opcionalmente, pérdida crítica y
máxima frecuencia de ruina. Validar finitud/rangos y rangos de costos; no
aplicar umbrales sin configurar. Versionar comparaciones inclusivas: PASS si
DD <= presupuesto, P10 >= piso y ruina <= techo cuando esté habilitado.

- Muestra insuficiente en cualquiera de los modelos → INCONCLUSIVE, sin usar
  el modelo más favorable; evidencia completa y algún criterio violado → FAIL;
  evidencia suficiente y todos pasan → PASS. Error, datos ausentes, versión
  desconocida o identidad dudosa: rechazo técnico/fail-closed, no FAIL
  financiero. No abrir OOS ante FAIL, INCONCLUSIVE ni rechazo técnico.
- Verificar integridad y suficiencia de **ambos** modelos primero, incluso si
  uno parece FAIL; luego combinar con regla versionada de severidad. No
  permitir que FAIL de un modelo oculte corrupción o ausencia del otro.
- Recomendación inicial para discusión, no calibración: 1.000 simulaciones,
  mínimo 30 trades por modelo, dropout 10%, DD P90 <= 30% capital, P10 >= 0%,
  techo de ruina opcional desactivado; stress obligatorio solo con supuestos
  aprobados. Estos números son hipótesis, no evidencia BTC ni habilitan órdenes.

## 5. Persistencia, reporting y resume

Fijar antes de cómputo hashes de campaña, candidato, YAML, ventana, outputs
Replay y trades de ambos modelos, capital, config completa, costo/funding y
versiones de engine, RNG, NumPy e interpolación. Persistir resultados y
veredictos por modelo, regla dual y hashes; canonizar unidades y serialización.
Reusar mecanismos de claims y evidencia existentes, no crear escritura paralela
que viole atomicidad. Repetir con seed y versiones fijadas produce mismo
resultado; versión incompatible requiere motor compatible o rechazo, no tolerancia
numérica silenciosa. No prometer igualdad cross-platform sin prueba.

Reporting reabre bytes, valida origen y bindings, rederiva costos, simulaciones,
agregados y regla de ambos modelos antes de combinar severidad; cualquier
alteración, dato ausente, configuración distinta o versión desconocida rehúsa.
Resume recupera exclusivamente resultados committed autenticados; interrupción
con claim incierto exige recuperación segura, no doble dispatch ni mutación de
policy histórica. Preservar lectura histórica de campañas sin etapa MC.

## 6. Familia A, escenarios y costo

Familia A conserva p-value de permutación como diagnóstico, sin cambiar sus
contratos ni introducirlo en DSR. El nuevo MC modela distribución condicional
con perturbaciones y política explícita; ninguno prueba edge. Escenarios
siguen siendo replays independientes de stress, no inputs encadenados a MC:
se aplican shocks desde baseline propio una sola vez. Declarar solapamiento
conceptual de fee/slip; no sumar sus PnL ni multiplicar penalizaciones entre
etapas. Documentar sus supuestos respectivos para no contar dos veces costos.

Cómputo sobre trades es esperablemente segundos, no medido aquí, y sin Replay
nuevo. Tiempo y memoria dependen de simulaciones × trades × modelos; usar
chunks determinísticos con orden RNG versionado, límites y benchmark antes de
prometer latencia. Ningún costo de esta etapa agrega trials de búsqueda.

## 7. Superficies futuras y gate de cache

Sujetas a aprobación y confirmación de interfaces, no autorizadas por este
archivo: nuevos `backend_nautilus/analysis/stats/campaign_montecarlo.py` y
`backend_nautilus/campaign/gates/monte_carlo.py`; adaptar
`backend_nautilus/campaign/driver.py`, `stage_runs.py`, `reporting.py`,
`contracts.py`, `store.py`, `authoring.py` y `scripts/run_campaign.py` para
política, transición, persistencia y recuperación. Si no existen los datos de
legs/funding necesarios, identificar productor exacto y solicitar autorización
adicional antes de modificarlo. No suponer que un cambio en el productor evita
la superficie hasheada.

Tests propuestos `backend_nautilus/tests/test_campaign_monte_carlo.py` y
`test_campaign_reporting.py`, `test_campaign_stage_runs.py`; documentación
`docs/CAMPAIGN_PIPELINE.md`, `docs/CAMPAIGN_OPERATOR_RUNBOOK.md`,
`docs/PASO6_ROBUSTNESS_PLAN.md`, `CLAUDE.md` si cambia contrato operativo.
Las rutas propuestas no están en directorios ni archivos hasheados de
`CLAUDE.md`; no agregar campos a `BacktestConfig` ni cambiar schema cache.
Si se necesita `engine_runner.py`, actores u otra superficie hasheada, parar y
pedir autorización explícita al owner con días de cache afectados; este diseño
no la concede.

## 8. Plan de pruebas y documentación

- RED público: dual y límites exactos de DD/P10/ruina, mínimo de trades,
  política ausente, compatibilidad histórica y orden de etapas antes de OOS.
- Semilla fija/golden con versión fijada, distintos seeds, orden de métodos,
  permutación conserva suma, bootstrap permite repetidos, dropout total y
  parcial, rachas y expectancy; capital inicial como pico y cruce de ruina.
- Legs maker/taker y parciales, haircut sin doble cargo, funding long/short,
  cruces 00/08/16, cobertura y ausencia de tabla/leg, sin falsas exposiciones;
  shocks adversos monotónicos sobre mismas muestras y fuentes versionadas.
- Integridad de ambos modelos aun con FAIL, tamper de YAML, trade, tabla,
  política y resultado; desconocido, truncado, nonfinite, mismatch IS/OOS;
  reporting rederiva, resume y crash alrededor de claim/commit sin doble trabajo.
- Preservar Familia A, DSR, escenarios y ladder anterior; benchmark acotado y
  determinismo repetido. Documentar unidades, límites i.i.d., costos, no
  calibración, política, recuperación, cobertura y diferencia con escenarios.

## 9. Decisiones para el owner

1. ¿Gate opt-in o default obligatorio? Recomiendo opt-in nuevo, histórico intacto.
2. ¿Ambos exit models y peor resultado? Recomiendo sí, integridad primero.
3. ¿Política piloto P90 30%, P10 >= 0%, mínimo 30 trades, n=1.000 y dropout
   10%? Recomiendo solo como hipótesis explícita; owner fija presupuesto real.
4. ¿Ruina gateada? Recomiendo desactivada hasta declarar pérdida crítica y
   frecuencia máxima con fundamento; seguir reportando una definición fijada.
5. ¿Rangos fee/slippage/funding? Recomiendo declaración por operador con fuente,
   sin inventar defaults; sin datos de exposición suficientes no ejecutar gate.
6. ¿Block bootstrap? Recomiendo diferir y advertir dependencia temporal.
7. ¿Dónde obtener legs y exposición funding verificables si faltan en Replay?
   Recomiendo análisis específico y autorización de superficies antes de código;
   nunca degradar a ceros ni tocar cache hasheado sin el gate del owner.
