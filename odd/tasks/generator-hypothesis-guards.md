# Generator: guardas de hipótesis, composición y diversidad de mecanismos

Rama `feat/generator-hypothesis-guards` desde `master` `f3a51a87`. Corrige los cinco hallazgos de las búsquedas reales F–J (GPT-6.2 Sol) antes de gastar más en generación.
L4 modifica únicamente el Replay Fresh acotado mediante precalentamiento opt-in; no toca archivos hasheados del cache Cribado, el modelo de fills, los gates de aprobación ni paper/live.

## Specs

- **S1** — «Investigar las cero señales en Replay, descartando problemas de warmup, disponibilidad de indicadores o diferencias de ejecución.» Evidencia: run `llm_ca26df5cb9d6` (I), estrategias #3405 `long_trapped_shorts_in_4h_uptrend` (88 operaciones en Cribado de diseño) y #3387 `long_trapped_shorts_trend_resumption` (98) → Fresh Replay 2026-09-22..28 `entry_signal_count: 0`, recibo `bounded Fresh lacks an in-window native fill`. Ambas usan `macd_4h` y `trapped_shorts_active_*`.
- **S2** — «Implementar restricciones explícitas de composición, independientes de la obediencia del LLM.» Evidencia: run G `llm_e71329e610f1`, brief pedía «Cada estrategia debe combinar al menos una condición obligatoria del módulo technical con otra de orderflow» → 0/15 con técnico en `required_conditions`, 3/15 efectivamente obligatorio por N de M. Run I pedía «sin ningún indicador VWAP» (cumplido 12/12 sólo por obediencia).
- **S3** — «Detectar abstenciones y detenerlas anticipadamente.» Evidencia: run H `llm_2395dc6b5df9`, 13/14 respuestas exactamente `---` (3 caracteres, `finish_reason: completed`), registradas como `fail_parse` «No se encontró YAML válido en la respuesta del LLM»; 2,684658 USD de 2,811590 sin YAML. Ambas plantillas del sistema ordenan `---` si no puede producir YAML válido (`templates/system_prompt_v2.txt:288-297`, `system_prompt.txt:283-292`).
- **S4** — «Validar la viabilidad de cada hipótesis contra el catálogo efectivo antes de pagar por su generación.»
- **S5** — «Medir diversidad de mecanismos operativos, no solamente cantidad de indicadores diferentes.» Evidencia: F–J 86 indicadores distintos en 58 YAML, pero p. ej. J con `vwap_session_position` en 10/15.

## Tasks

| ID | Specs | Ruta | Commit |
|----|-------|------|--------|
| T1 | S1 | explore read-only: diagnóstico de cero señales (cache vs Fresh, warmup, disponibilidad) | hecho (L3), sin commit |
| T2 | S3 | writer backend: clasificar abstención, feedback, corte temprano | `546f16db` |
| T3 | S5 | writer backend+UI: métrica de diversidad de mecanismos | `c6f73de0` |
| T4 | S2 | writer backend: `composition` tipada, enforcement determinístico, prompt | `d2b5cba8` |
| T5 | S4 | writer backend: viabilidad en preflight y admisión contra catálogo efectivo | `8ae2fccb` |
| T6 | S2, S4 | writer frontend: controles de composición en Lanzar LLM + diagnóstico de viabilidad | `daa2edf0` |
| T7a | S1 | writer: precalentamiento de 14 días en el Fresh acotado (L4) | `1e5154c3` |
| T7b | S1, S4 | writer: warmup por clave y bloqueo previo de lo que necesite más de 21 días (L4) | `e2290896` |
| T7c | S1, S4 | writer: preflight y admisión exigen OI también en los 14 días de precalentamiento (L5) | `81df3175` |
| T8 | S1–S5 | verify independiente + regresión amplia | verificado (L7–L9); commit documental final pendiente |

## Log

- **L1** (pedido original, verbatim): «soluciona!!! Mi diagnóstico

 El Generator mejoró técnicamente, pero todavía no demostró que haya mejorado su capacidad de encontrar estrategias rentables.

 Tenemos diversidad de nombres de indicadores, pero eso no garantiza diversidad de mecanismos de mercado ni fidelidad a la hipótesis solicitada.

 Antes de seguir gastando dinero en generaciones, priorizaría:

 1. Investigar las cero señales en Replay, descartando problemas de warmup, disponibilidad de indicadores o diferencias de ejecución.
 2. Implementar restricciones explícitas de composición, independientes de la obediencia del LLM.
 3. Detectar abstenciones y detenerlas anticipadamente.
 4. Validar la viabilidad de cada hipótesis contra el catálogo efectivo antes de pagar por su generación.
 5. Medir diversidad de mecanismos operativos, no solamente cantidad de indicadores diferentes.»
- **L2** (decisiones de diseño del coordinador):
  - Composición = campo opcional tipado `run_config.composition` controlado por el operador (no el brief, que sigue siendo intención no confiable). Ausente ⇒ comportamiento idéntico al actual. Reglas: `required_modules` (cada módulo debe ser *efectivamente obligatorio*), `required_indicator_patterns` (cada patrón debe matchear al menos una condición efectivamente obligatoria), `forbidden_indicator_patterns` (ninguna condición, requerida u opcional, puede matchear). *Efectivamente obligatorio* = está en `required_conditions`, o en `optional_conditions` de forma que toda combinación que satisface `min_required` lo incluye (`min_required > cantidad de opcionales que no cumplen la regla`).
  - El enforcement es determinístico, después del parse y antes de cualquier backtest: una violación rechaza con capa `composition`, feedback que nombra la regla y claves válidas del catálogo efectivo, sin Cribado. Mismo comportamiento Classic y Milestone. No relaja gates financieros ni de aprobación.
  - Abstención = respuesta cuyo contenido, sin espacios, es vacío o sólo `---`. Se registra con capa propia `abstention` (no `parse`). Tras `max_consecutive_abstentions` (default 2) consecutivas el run termina con razón terminal explícita; el gasto ya incurrido se mantiene y se reporta.
  - Viabilidad: preflight y admisión (incluido reintento escalonado) rechazan antes de persistir/spawnear si alguna regla de composición no tiene claves compatibles en el catálogo efectivo del run (módulos permitidos, exclusiones, familias sin cobertura histórica, compatibilidad Nautilus), o si una regla prohibida vacía un módulo obligatorio. Error en español con la regla exacta.
  - Diversidad de mecanismos = firma determinística por YAML (dirección + conjunto ordenado de familias semánticas de condiciones efectivamente obligatorias). Por run: mecanismos distintos, entropía normalizada, participación del mecanismo dominante, junto a indicadores distintos. Sólo medición, no gate ni ranking financiero.
- **L3** (evidencia T1, observada por el coordinador vía GET Lab): #3405 `required trapped_shorts_active_15m == true`, `optional min_required 2` de `[macd_4h, volume_15m_percentile]`; #3387 igual con `trapped_shorts_active_5m` y `[macd_4h, trades_5m_percentile]` ⇒ `macd_4h` efectivamente obligatorio. #3389 (sin `macd_4h`) tuvo 4 señales. Explorador: `macd_4h` necesita 78 barras 4h ≈ 13 días (`technical_actor.py:170-187,667-669`, `native/engine/src/technical.rs:73`); el actor técnico no siembra desde klines; `milestone_runtime.py:34-54` lanza el Fresh acotado sólo con las fechas del holdout (7 días) y sin warmup general; una condición sobre `None` evalúa falso (`trigger_evaluator.py:288-299`). Causa: arranque frío del Replay acotado.
- **L4** (decisión del owner, opción elegida verbatim): «Precalentar 14 días y bloquear lo que no alcance (recomendado)» — «El Replay procesa 14 días previos sin operar ni contar resultados; mide solo los 7 días reservados. El Generator rechaza antes del Cribado las estrategias cuyos indicadores necesiten más de 21 días. El Replay tarda unas 3 veces más.» ⇒ T7a: precalentamiento de 14 días en el Fresh acotado de Milestone (sin entradas ni fills antes del holdout; evidencia, métricas y fills sólo del holdout; nunca tocar `BacktestConfig` ni la superficie hasheada). T7b: tabla determinística de warmup por clave y rechazo/ocultamiento previo al Cribado de toda referencia (requerida, opcional o de salida) a claves que necesiten más de 21 días, según el texto literal del owner («estrategias cuyos indicadores necesiten más de 21 días»): una condición opcional o de salida sobre un indicador en None nunca se cumple dentro de la ventana sellada.
- **L5** (hallazgo del coordinador, T7a unidad 3): con precalentamiento el Replay procesa 14 + 7 días; la evidencia de inputs ahora cubre los días de precalentamiento y queda `partial` si falta OI en ellos (fail closed, correcto). El guard de admisión `_ensure_holdout_oi_or_400` sólo revisa los 7 días sellados ⇒ T7c: preflight, admisión y reintento escalonado deben revisar también los 14 días de precalentamiento con el mismo mensaje en español, para no pagar una búsqueda cuya validación no puede verificarse.
- **L6** (estado al cierre de implementación, coordinador): T1–T7c implementados sin commit (pausa de commits pedida por la sesión de traslado a D:\RTB-Flow). Verificado por el coordinador: abstención 24+7, diversidad 6, composición 33+30, viabilidad 11, UI Lanzar 25 (body por defecto idéntico a f3a51a87), OI 21 días 84, warmup Milestone 8. Reportado por writers: Generator 1.487, root tests 1.471/1 skip, componentes Generator+hooks 438, Nautilus precalentamiento pytest exit 0 (job-142). Corrección incidental: import `date` sombreado en `fresh_run_artifacts.py` rompía la recuperación de validaciones con ventana inclusiva. Discriminador Milestone = `run.holdout_window` (sólo lo asigna `screening_milestone`, `generator_routes.py:3625-3634`). En ese momento quedaba pendiente T8; resultado posterior en L7–L9.
- **L7** (T8, verificación independiente): `mxle6qzf-3-7i5l` encontró S2–S5 satisfechos en los casos ejercitados y S1 pendiente; `mxles4iw-8-gpqw` cerró S1 tras la corrección. CLI real con `--signal-start --parity-report`: 2 native / 2 compat, divergencia 50%, frente a 3 / 66,67% antes; el fill antiguo de medianoche fue rechazado. Resultado corregido: 2 señales, 4 fills, 2 trades; recibo propiedad de la CLI con 21 checkpoints ordenados, cero trades en precalentamiento y 21 fechas de OI; equity 500→501,20→498,76, PF 0,491803 y DD 0,486832%. Manipular un fill temprano fue rechazado incluso tras rehashear; sin flags, outputs byte-idénticos a `f3a51a87`.
- **L8** (regresión): T5: 17 tests backend focalizados, 19 relacionados y 6 UI, incluyendo el POST final con mock real. Classic LONG sin preflight de composición y prompt idéntico a `f3a51a87`. Generator amplio job-1: 2.970 pass / 13 failed / 1 skip por `requests` ausente en el entorno Nautilus; job-2 con Python que incluye `requests`: 2.983 pass / 1 skip. Nautilus PR gate: `GATE_PASS`, 189 pass / 1 skip / 18 deselected; divergencia informativa 16,46%, no paridad live. Además, 47 focalizados y 25 CLI/recibo verificados por el coordinador.
- **L9** (límites, estado previo a L10): sin tape de producción, build de aplicación, suite Nautilus completa, llamadas pagas ni deployment; ACL de RDD desconocida y sin cambios. Los commits locales de las unidades siguen pendientes. Esta actualización es sólo documentación: excepción test-first por no cambiar comportamiento; verificación estructural con `git diff --check HEAD -- odd/tasks/generator-hypothesis-guards.md`.
- **L10** (cierre local, coordinador): las ocho unidades T2–T7c fueron committeadas y verificadas contra sus árboles; hashes en la tabla. T4 tiene 517 líneas de diff y T7a 706: ambas son unidades cohesivas que conservan tests y documentación junto al comportamiento. T1 es el diagnóstico de L3; T8 queda para el commit documental final, sin hash autorreferencial. Sin publicación.
