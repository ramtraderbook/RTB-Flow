# Cribado: corrección del hallazgo de selección económica

**Estado: hallazgo retirado; no es un pendiente de implementación.**
El ítem «Selección de estrategias en el builder usando resultados aproximados del cache»
y la propuesta de quitar sus filtros económicos partieron de un diagnóstico incorrecto.
No se cambiaron filtros ni código del programa para cerrar este ítem.

## Qué hace el código auditado

La separación siguiente ya existía en el commit `90b080143dee9f2e1abf0ebbed2d6218e7ebe7be`:

1. `FitnessEvaluator` calcula métricas, filtros y score económicos como diagnóstico.
2. El worker aplica integridad de evaluación y luego `_apply_screening_authority()`:
   sustituye `passes_filters` por elegibilidad de evidencia y pone `fitness_score=0.0`.
3. SCREENING exige validez/soporte de indicadores, clasificación SCREENING, evaluación
   limpia, cobertura positiva y señales de entrada positivas; no decide ese pase por PnL/PF/WR.
4. La shortlist dedicada prioriza cobertura y señales, con identidad estable y manejo
   de diversidad. No es un ranking por ganancias aproximadas.

Fuentes: [worker Nautilus](../backend_nautilus/generator/nautilus_batch_worker.py),
[prioridad SCREENING](../backend/generator/screening_priority.py) y
[coordinador](../backend/generator/milestone_coordinator.py).

El endpoint legado `/llm/runs/{run_id}/top` es otro consumidor: ordena el campo fitness
que este worker deja en cero. Esta corrección no certifica ese endpoint, todos los
consumidores históricos ni cada efecto del feedback adaptativo.

## Qué se corrigió de la interpretación anterior

El primer análisis llamó directamente a `FitnessEvaluator` sobre resultados CLI y
confundió sus flags/score intermedios con la selección final del builder. Los importes
medidos siguen siendo evidencia económica local, pero aquella inferencia era incorrecta.
Al aplicar las funciones reales posteriores, los cinco fixtures iniciales resultaban
**elegibles en SCREENING**, aunque fallaban los filtros económicos diagnósticos.

No reabrir este ítem como «hay que quitar filtros económicos» ni presentar la separación
como una implementación nueva. Conservar la evaluación económica y los gates de Replay
no contradice esta disposición.

## Evidencia ampliada, limitada al estudio local

- Cohorte nueva del generador AUTO real: 180 candidatas; 63 elegibles en SCREENING.
- Ventana común: 2026-08-31 a 2026-09-01, dos días y arranque frío.
- Capital virtual: 5.000 USDT, leverage 5, taker 0,055 %, maker 0,02 %, slippage 0,01 %.
- Ocho casos: primeras cuatro prioridades y cuatro omitidas según reglas prefijadas.
  El corte en cuatro es un presupuesto del estudio, **no una configuración atribuida
  a producción ni un descarte permanente de las demás**.
- Ocho controles de paridad contra Replay compat y ocho Replay Nautilus completados.
- Cribado y Replay coincidieron en el signo del PnL en los ocho casos. Hubo tres
  inversiones del orden económico entre variantes perdedoras; no igualdad universal.
- Las primeras cuatro prioridades perdieron. Dos variantes de prioridad 55/56 dieron
  +0,4643 USDT en Cribado y +0,4375 USDT en Replay ajustado por costos, pero ejecutaron
  **la misma única operación**. Ninguna de las ocho pasó todos los filtros económicos
  del evaluador; las positivas no alcanzaron el mínimo de diez trades.

Esto muestra que priorizar actividad no equivale a ordenar por rentabilidad. No demuestra
que se haya omitido un bot con edge validado ni justifica cambiar automáticamente la
política. La muestra es pequeña, enriquecida y no permite estimar tasas poblacionales;
no hubo funding modelado, pruebas fuera de muestra ni validación operativa en vivo.
Los finalistas siguen requiriendo Replay fresco y los gates de promoción.

Los informes completos permanecen como evidencia **local ignorada**, cuando esté
presente, en `results/spa_90b0801/size_valid/priority_audit_report.{md,json}` y la corrección
del análisis inicial en `results/selection_audit_20260831_20260901_90b0801/production_screening_correction.{md,json}`.
Un clon sin esos datos no reproduce el estudio sólo por contener este documento.
No reconstruir cachés ni relanzar las corridas por esta nota de cierre.

## Memoria y pendientes

El hallazgo original y su listado de pendientes en Engram fueron corregidos en las
observaciones `14794` y `14796`; las notas históricas `14838` y `14841` quedaron cerradas,
sin instrucciones de repetir corridas. La disposición y el resultado final se conservan
en `14926` y `14922`. Se preserva la trazabilidad, no una recomendación activa de quitar filtros.

Esta disposición no cierra otros pendientes de Generator, Replay, UI o promoción.
Ver [manual del Generator](../manual/GENERATOR.md) y [LLM Generator](LLM_GENERATOR.md).
