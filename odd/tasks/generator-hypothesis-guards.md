# Generator: guardas de hipótesis, composición y diversidad de mecanismos

Rama `feat/generator-hypothesis-guards` desde `master` `f3a51a87`. Corrige los cinco hallazgos de las búsquedas reales F–J (GPT-6.2 Sol) antes de gastar más en generación.
No toca la superficie hasheada del cache Cribado, ni fills, PnL, gates de aprobación, paper/live ni el Replay Nautilus.

## Specs

- **S1** — «Investigar las cero señales en Replay, descartando problemas de warmup, disponibilidad de indicadores o diferencias de ejecución.» Evidencia: run `llm_ca26df5cb9d6` (I), estrategias #3405 `long_trapped_shorts_in_4h_uptrend` (98 operaciones en Cribado de diseño) y #3387 `long_trapped_shorts_trend_resumption` (88) → Fresh Replay 2026-09-22..28 `entry_signal_count: 0`, recibo `bounded Fresh lacks an in-window native fill`. Ambas usan `macd_4h` y `trapped_shorts_active_*`.
- **S2** — «Implementar restricciones explícitas de composición, independientes de la obediencia del LLM.» Evidencia: run G `llm_e71329e610f1`, brief pedía «Cada estrategia debe combinar al menos una condición obligatoria del módulo technical con otra de orderflow» → 0/15 con técnico en `required_conditions`, 3/15 efectivamente obligatorio por N de M. Run I pedía «sin ningún indicador VWAP» (cumplido 12/12 sólo por obediencia).
- **S3** — «Detectar abstenciones y detenerlas anticipadamente.» Evidencia: run H `llm_2395dc6b5df9`, 13/14 respuestas exactamente `---` (3 caracteres, `finish_reason: completed`), registradas como `fail_parse` «No se encontró YAML válido en la respuesta del LLM»; 2,684658 USD de 2,811590 sin YAML. Ambas plantillas del sistema ordenan `---` si no puede producir YAML válido (`templates/system_prompt_v2.txt:288-297`, `system_prompt.txt:283-292`).
- **S4** — «Validar la viabilidad de cada hipótesis contra el catálogo efectivo antes de pagar por su generación.»
- **S5** — «Medir diversidad de mecanismos operativos, no solamente cantidad de indicadores diferentes.» Evidencia: F–J 86 indicadores distintos en 58 YAML, pero p. ej. J con `vwap_session_position` en 10/15.

## Tasks

| ID | Specs | Ruta | Commit |
|----|-------|------|--------|
| T1 | S1 | explore read-only: diagnóstico de cero señales (cache vs Fresh, warmup, disponibilidad) | — |
| T2 | S3 | writer backend: clasificar abstención, feedback, corte temprano | — |
| T3 | S5 | writer backend+UI: métrica de diversidad de mecanismos | — |
| T4 | S2 | writer backend: `composition` tipada, enforcement determinístico, prompt | — |
| T5 | S4 | writer backend: viabilidad en preflight y admisión contra catálogo efectivo | — |
| T6 | S2, S4 | writer frontend: controles de composición en Lanzar LLM + diagnóstico de viabilidad | — |
| T7 | S1 | writer: corrección derivada de T1 si la causa es del sistema (fuera de superficie hasheada) | — |
| T8 | S1–S5 | verify independiente + regresión amplia | — |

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
