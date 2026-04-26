# ADR: LLM Generator v2 — Pipeline Semántico con Arquetipos

**Fecha:** 2026-04  
**Estado:** Implementado  
**Contexto:** `backend/generator/llm_designer/`, `backend/llm/semantic_catalog.yaml`, `backend/signals/semantic_validator.py`

---

## Contexto

El LLM Generator v1 (`StrategyIterator` original) producía YAMLs **sintácticamente válidos** pero
**semánticamente pobres**. Patrones recurrentes observados:

1. **Mezcla de horizontes** — `delta_accum_24bars_1D` (macro, ~1 mes) junto a `sweep_detected_5m`
   (evento de scalping). Tesis operativas incompatibles en la misma estrategia.
2. **Redundancia semántica** — `delta_accum_24bars_4h > 0` + `cvd_4h > 0` como dos `required`
   distintos. Ambos miden el mismo flujo neto con diferente nombre.
3. **Triggers usados como filtros** — `breakout_confirmed == true` como condición permanente.
   Un evento puntual no puede estar siempre activo.
4. **Ausencia de tesis** — el LLM elegía indicadores por superficie léxica, sin lógica operativa.

**Causa raíz:** el catálogo v1 solo exponía `name`, `type` y descripción básica. Sin metadata de
horizonte, familia o rol, el LLM no tenía información para razonar sobre compatibilidad semántica.

---

## Decisión

Rediseñar el pipeline con tres piezas nuevas:

### 1. Catálogo Semántico (`backend/llm/semantic_catalog.yaml`)

Fuente de metadata por indicador: `family`, `horizon`, `role_hint` (`trigger` | `filter` | `context`),
`compatible_archetypes`, `incompatible_with`. Tamaño: ~1.238 entradas.

Se mantiene **separado** del `IndicatorRegistry` (runtime) porque:
- El registry es runtime state; el catálogo semántico es metadata estática.
- El registry puede no estar disponible en el subprocess worker.
- La metadata semántica se edita independientemente del código de indicadores.

### 2. Arquetipos (`backend/generator/llm_designer/archetypes.py`)

4 arquetipos que definen tesis operativas con `required_families`:

| Arquetipo | Tesis |
|-----------|-------|
| `momentum_continuation` | Seguir flujo direccional |
| `mean_reversion_rejection` | Rechazo en nivel de referencia |
| `breakout_confirmation` | Rotura confirmada de período |
| `positioning_squeeze_continuation` | Squeeze de posiciones (trapped + OI) |

El `PromptBuilder` filtra el catálogo semántico al subset compatible con el arquetipo antes de
construir el prompt. El LLM recibe un espacio de búsqueda reducido y una tesis explícita.

### 3. Validador Semántico (`backend/signals/semantic_validator.py`)

Reglas R01-R08 aplicadas **después** de la validación sintáctica:

| Regla | Qué rechaza |
|-------|------------|
| R01 | Mezcla de horizontes entre indicadores del mismo rol |
| R02 | Redundancia semántica (misma familia + TF en required) |
| R03 | Triggers usados como condiciones permanentes (required) |
| R04 | Incoherencia: contexto con TF menor que trigger |
| R05 | Sin trigger real (al menos 1 obligatorio) |
| R06 | Indicadores deprecated o internal |
| R07 | Incompatibilidad de dirección |
| R08 | exit_config fuera de rangos razonables |

**RA01** (en `archetypes.py`): el YAML debe satisfacer las `required_families` del arquetipo.
Se implementa en `archetypes.py` — no en `semantic_validator.py` — porque:
- `semantic_validator.py` debe ser standalone (sin dependencias de runtime ni de arquetipos).
- RA01 requiere conocer la spec del arquetipo específico seleccionado.
- Colocar RA01 en `semantic_validator.py` requeriría pasar el arquetipo como parámetro adicional
  y acoplar el validador genérico al sistema de arquetipos. Separación más limpia.

---

## Modo de Ejecución: Subprocess

`POST /api/generator/llm/runs` lanza el worker en un **proceso separado** (`subprocess.Popen`).

**Por qué subprocess y no asyncio task:**
- El loop de generación (LLM + backtest) puede tardar decenas de minutos y hace operaciones
  CPU-bound (replay de backtesting). Correr en el event loop de FastAPI bloquearía el servidor.
- Un subprocess puede ser killed limpiamente si el servidor se reinicia, sin dejar threads huérfanos.
- Permite reinicios del servidor sin interrumpir un run en curso (el subprocess sobrevive).

**Comunicación a través de SQLite:**
- El worker escribe iteraciones en `GeneratorStorage`.
- El servidor lee desde DB en los endpoints `/status`, `/iterations`, `/top`.
- La señal de parada (`stop_requested=1`) también viaja por DB.
- El watcher asyncio (`_watch_subprocess`) en el servidor es un observer liviano: solo espera
  `proc.wait()` y limpia `_current_run_id`, `_current_task`, `_current_process`.

---

## Dos Catálogos — Distintos Propósitos

| Catálogo | Fuente | Tamaño aprox. | Propósito |
|----------|--------|---------------|-----------|
| Runtime | `IndicatorRegistry` (memoria) | ~743 | Validación sintáctica: ¿existe el indicador? ¿está disponible en este modo de backtest? |
| Semántico | `semantic_catalog.yaml` (archivo) | ~1.238 | Metadata: familia, horizonte, rol. Para filtrado por arquetipo y validación R01-R08 |

El catálogo semántico tiene más entradas porque incluye indicadores que el runtime no expone en
todos los modos (ej. indicadores depth no disponibles en modo `fast`).

---

## Retry Semántico

Si la validación semántica falla, `_run_semantic_validation_with_retry` envía el feedback
estructurado al LLM y solicita una corrección. Máximo 2 reintentos.

Después de un reintento exitoso, **se re-valida sintácticamente** antes de aceptar el YAML
corregido. Sin este paso, el LLM podría "corregir" el error semántico introduciendo un nuevo
error sintáctico (indicador inexistente, estructura inválida).

Si el LLM falla al responder en el reintento (timeout, error de API), el pipeline pasa a través
con el YAML original — se prefiere continuar el loop sobre perder una iteración por un fallo
transitorio del proveedor.

---

## Alternativas Consideradas

### A1: Aumentar el system prompt con reglas explícitas (sin validador)

❌ Rechazado. Los LLMs no respetan reglas declarativas de forma confiable cuando el espacio de
generación es grande. Un validador determinístico es más robusto.

### A2: Un solo catálogo unificado (runtime + semántico)

❌ Rechazado. El `IndicatorRegistry` es runtime state mutable. El catálogo semántico es metadata
estática. Mezclarlos acoplaría el ciclo de vida de los indicadores con el de la metadata semántica,
dificultando actualizaciones independientes.

### A3: RA01 en `semantic_validator.py`

❌ Rechazado. `semantic_validator.py` debe ser standalone y testeable sin conocimiento de
arquetipos. Ver sección de decisión sobre RA01 arriba.

### A4: Más de 4 arquetipos

⏸ Diferido. Se pueden añadir arquetipos adicionales sin cambios de arquitectura. Los 4 actuales
cubren los patrones de Order Flow más relevantes para BTCUSDT scalping/intradía.

---

## Consecuencias

**Positivas:**
- La calidad semántica de las estrategias generadas mejora independientemente del modelo LLM usado.
- El validador semántico es reutilizable para estrategias escritas manualmente (Paso 7).
- El catálogo semántico es la fuente de verdad para documentar el "qué mide" cada indicador.
- El subprocess aísla el loop de generación del servidor FastAPI.

**Negativas / Trade-offs:**
- El catálogo semántico (~1.238 entradas) requiere mantenimiento manual cuando se añaden indicadores.
- Los arquetipos fijos pueden perder oportunidades en patrones no cubiertos.
- El retry semántico añade latencia y costo si el LLM falla con frecuencia.

---

## Referencias

- `backend/generator/llm_designer/archetypes.py` — 4 arquetipos + RA01
- `backend/generator/llm_designer/iterator.py` — loop principal con retry semántico
- `backend/generator/llm_designer/prompt_builder.py` — PromptBuilder v2 con filtrado de catálogo
- `backend/signals/semantic_validator.py` — R01-R08 standalone
- `backend/llm/semantic_catalog.yaml` — metadata semántica (~1.238 entradas)
- `docs/LLM_GENERATOR.md` — documentación operacional del sistema
