# LLM Generator v2 — Rediseño Semántico

> **Estado:** ARCHIVO HISTÓRICO / DISEÑO ORIGINAL.
> Este documento describe la propuesta que dio origen al pipeline semántico v2. Gran parte ya fue
> implementada y evolucionó. **No usar como guía operativa actual.**
>
> **Fuente de verdad actual:** [`../LLM_GENERATOR.md`](../LLM_GENERATOR.md)
>
> **Uso recomendado:** consultar este archivo solo para entender el razonamiento de diseño detrás de
> arquetipos, catálogo semántico y validación RA01/R01-R08.
>
> **Fecha de diseño:** 2026-04

---

## 1. Por qué un rediseño

### 1.1 Problema del generator actual (v1)

El `StrategyIterator` actual combina indicadores en YAMLs mediante un LLM que recibe como contexto:

- Nombres de indicadores del catálogo (`backend/llm/catalog.py`)
- Ejemplos de estrategias pasadas
- Feedback de fitness de iteraciones anteriores

El LLM produce YAMLs **sintácticamente válidos** (schema correcto, indicadores existentes) pero **semánticamente pobres**. Patrones observados:

1. **Mezcla de horizontes incoherente** — `delta_accum_24bars_1D` (macro, 1 mes de contexto) como `required` junto a `sweep_detected_5m` (evento de scalping). Son tesis operativas distintas metidas en la misma estrategia.
2. **Redundancia semántica** — `delta_accum_24bars_4h > 0` + `cvd_4h > 0` como dos required distintos. Miden lo MISMO con nombre diferente.
3. **Triggers usados como filtros** — `breakout_confirmed == true` como required permanente. Un evento puntual no puede ser condición que deba estar activa siempre.
4. **Ausencia de tesis** — estrategias que parecen random porque el LLM eligió indicadores por superficie léxica, no por lógica operativa.

### 1.2 Causa raíz

El catálogo actual solo expone `name`, `type` y `description` básica. El LLM **no tiene cómo saber** que `delta_accum_24bars_1D` es macro y `sweep_detected_5m` es scalping, ni que `delta` y `cvd` del mismo TF son redundantes. Le pedimos razonamiento operativo sobre metadata que no existe.

### 1.3 Hipótesis del rediseño

Si el catálogo pasa a ser **semántico** — cada indicador con horizonte, familia, rol y reglas de compatibilidad explícitas — y el LLM genera **dentro de arquetipos** predefinidos con catálogo pre-filtrado, entonces:

- El espacio de generación se reduce a combinaciones estructuralmente válidas
- El validador rechaza automáticamente lo que queda fuera
- La calidad semántica sube sin depender de la "inteligencia" del modelo

---

## 2. Arquitectura objetivo

```
┌─────────────────────────────────────────────────────────────────────────┐
│                          LLM GENERATOR v2                                │
└─────────────────────────────────────────────────────────────────────────┘

        ┌──────────────────────┐
        │  IndicatorRegistry   │  ← Fuente de verdad runtime (ya existe)
        │  (backend/indicators)│
        └──────────┬───────────┘
                   │
                   ▼
        ┌──────────────────────┐
        │  SemanticCatalog     │  ← NUEVO — metadata semántica de
        │  (semantic_catalog   │     cada indicador (horizon, family,
        │   .yaml)             │     role, incompatibilities, etc.)
        └──────────┬───────────┘
                   │
                   ▼
        ┌──────────────────────┐
        │  Archetype Selector  │  ← NUEVO — elige arquetipo objetivo
        │  (round-robin inicial│     (momentum_continuation, mean_rev,
        │   o config-driven)   │      breakout_confirmation, ...)
        └──────────┬───────────┘
                   │
                   ▼
        ┌──────────────────────┐
        │  Catalog Filter      │  ← NUEVO — reduce el catálogo al
        │  (por arquetipo)     │     subset válido para ese arquetipo
        └──────────┬───────────┘
                   │
                   ▼
        ┌──────────────────────┐
        │  PromptBuilder v2    │  ← REESCRITO — inyecta arquetipo +
        │                      │     catálogo filtrado + reglas +
        │                      │     ejemplos semánticos
        └──────────┬───────────┘
                   │
                   ▼
        ┌──────────────────────┐
        │  LLM (Anthropic /    │
        │  OpenCodeZen)        │
        └──────────┬───────────┘
                   │
                   ▼
        ┌──────────────────────┐
        │  ResponseParser      │  ← existente, sin cambios mayores
        └──────────┬───────────┘
                   │
                   ▼
        ┌──────────────────────┐
        │  Validator chain     │
        │  1. Syntactic        │  ← ya existe (strategy_validator.py)
        │  2. Semantic         │  ← NUEVO (semantic_validator.py)
        │  3. Archetype match  │  ← NUEVO (parte del semantic val.)
        └──────────┬───────────┘
                   │
          ┌────────┴────────┐
          ▼                 ▼
    ✅ ACCEPT          ❌ REJECT
          │                 │
          │                 ▼
          │         ┌──────────────┐
          │         │ Retry loop   │ ← máx 2 reintentos con
          │         │ (feedback a  │    feedback estructurado
          │         │  LLM)        │    sobre regla violada
          │         └──────────────┘
          ▼
    ┌──────────────┐
    │ GeneratorEngine│  ← ya existe
    │ → Backtest    │
    │ → Fitness     │
    │ → Storage     │
    └───────────────┘
```

---

## 3. Modelo de datos — Catálogo semántico

Cada indicador del `IndicatorRegistry` tiene una entrada en `semantic_catalog.yaml` con estos campos:

### 3.1 Campos obligatorios

| Campo | Tipo | Valores permitidos | Descripción |
|-------|------|-------------------|-------------|
| `name` | str | nombre exacto del registry | Clave de cruce con `IndicatorRegistry` |
| `horizon` | enum | `scalping` \| `intraday` \| `intraday_long` \| `macro_context` \| `macro` | Horizonte operativo. Deriva del TF del indicador si lo tiene. |
| `family` | enum | lista cerrada (ver 3.2) | Agrupación semántica. Dos indicadores de misma family + horizon son redundantes. |
| `role_hint` | enum | `trigger` \| `filter` \| `context` \| `either` | Rol natural: trigger = evento puntual, filter = estado continuo. |
| `data_type` | enum | `continuous` \| `boolean` \| `categorical` \| `ratio` | Tipo de dato — constriñe operadores permitidos. |
| `semantic_description` | str | libre, español | Qué SIGNIFICA operativamente (no qué calcula). |

### 3.2 Lista cerrada de families

- `orderflow_momentum` — Delta, CVD y derivados de flujo acumulado
- `orderflow_event` — Sweep, absorción, trapped, imbalance puntuales
- `volume_regime` — Volume Analysis, Trade Activity, régimen/percentiles
- `price_level` — VWAP, VPOC, VAH/VAL, previous high/low
- `price_level_event` — breakout, tap, false breakout
- `depth_liquidity` — Walls, stacking, pulling, LTHT (Módulo 3.2)
- `depth_event` — Spoofing, layering, liquidity shifts
- `positioning` — OI, Net L/S, divergencias OI/precio
- `market_structure` — HH/HL, LH/LL, market mode

> Si un indicador no encaja, se marca `TODO-HUMAN` en el poblado y se propone nueva family con justificación. Nunca se inventa ad-hoc.

### 3.3 Campos opcionales

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `typical_thresholds` | list[float] | Para `continuous`: 3-5 puntos de referencia (muy bajo, neutro, muy alto). Ayuda al LLM a proponer valores sensatos. |
| `interpretation` | dict | `{positive: "...", negative: "...", neutral: "..."}` — qué implica cada signo. |
| `incompatible_with` | list[str] | Indicadores redundantes o contradictorios en la misma estrategia. |
| `requires_context` | bool | Si el indicador solo tiene sentido con otro que aporte dirección/estado previo. |

### 3.4 Ejemplo poblado

```yaml
- name: delta_accum_24bars_4h
  horizon: macro_context
  family: orderflow_momentum
  role_hint: filter
  data_type: continuous
  semantic_description: >
    Flujo comprador neto acumulado en las últimas 24 barras de 4H (~7 días).
    Representa el sesgo direccional del Order Flow en contexto semanal.
  typical_thresholds: [-500, -100, 0, 100, 500]
  interpretation:
    positive: "Presión compradora sostenida en la semana"
    negative: "Presión vendedora sostenida en la semana"
    neutral: "Equilibrio — sin sesgo claro"
  incompatible_with:
    - cvd_4h  # Mide lo mismo con otra fórmula
  requires_context: false

- name: sweep_detected_5m
  horizon: scalping
  family: orderflow_event
  role_hint: trigger
  data_type: boolean
  semantic_description: >
    Sweep de liquidez detectado en barra 5m. Evento puntual —
    NO es estado permanente.
  interpretation:
    positive: "Stop hunt activo — posible reversión"
    negative: "N/A (booleano)"
  incompatible_with: []
  requires_context: true  # Sweep sin dirección de contexto no orienta trade
```

---

## 4. Reglas de compatibilidad (validador semántico)

Reglas declarativas verificables. Violaciones se reportan como `ERROR` (bloquea) o `WARNING` (permite con reporte).

| # | Regla | Severidad | Racional |
|---|-------|-----------|----------|
| R1 | `required_conditions` NO puede contener indicadores con `role_hint=trigger` | ERROR | Un evento puntual no puede ser condición permanente. Debe ser trigger (en `entry_trigger`) o en `optional`. |
| R2 | No puede haber 2+ required con mismo `(family, horizon)` | ERROR | Redundancia semántica — dos medidores del mismo fenómeno. |
| R3 | Al menos 1 required debe tener `horizon ∈ {scalping, intraday}` | ERROR | Una estrategia sin horizonte operativo corto no tiene disparador — es solo filtro macro. |
| R4 | Ninguna condición puede usar un indicador listado en `incompatible_with` de otra condición de la misma estrategia | ERROR | Redundancia explícita declarada en el catálogo. |
| R5 | Si indicador tiene `requires_context=true`, debe existir otra condición que aporte dirección/estado (de mismo family o family afín) | WARNING | Sweep sin contexto de sesgo es ruido. |
| R6 | Máximo 3 `required` y máximo 6 `optional` | WARNING | Estrategias hinchadas no se validan bien en backtest. Tope sanity. |
| R7 | `horizon` del arquetipo debe coincidir con el `horizon` mayoritario de los required (coherencia de tesis) | ERROR | Un arquetipo `scalping` con 2 required macro y 1 scalping es incoherente. |

> Las reglas viven en el schema (`semantic_catalog.yaml` sección `rules`) o en el módulo del validador. Agregar nuevas reglas NO debería requerir reescribir el validator — solo declararlas.

---

## 5. Arquetipos de estrategia

Un **arquetipo** es una plantilla estructural que define qué tipos de indicadores aparecen en `required` vs `optional`, qué horizontes domina, y qué defaults tiene de sizing/salida.

### 5.1 Arquetipos iniciales (v2.0)

#### `momentum_continuation`

> Operar a favor de un flujo direccional sostenido cuando aparece un disparador de scalping/intradía en la misma dirección.

- **Horizonte:** scalping / intraday
- **Required esperado:**
  - 1 indicador `orderflow_momentum` con `horizon=macro_context` (sesgo semanal)
  - 1 indicador `price_level` con `horizon ∈ {scalping, intraday}` (referencia operativa)
- **Entry trigger:**
  - 1 indicador `role_hint=trigger` (sweep, breakout, absorción, trapped)
- **Optional (N de M):**
  - Confirmaciones de `volume_regime`, `positioning`, `depth_liquidity`
- **Posición:** `base_pct: 1.0`, `per_extra_optional: 0.25`, `max_pct: 2.0`

#### `mean_reversion`

> Operar en contra de extremos dentro de un rango bien definido cuando aparece un evento de rechazo.

- **Horizonte:** scalping / intraday
- **Required esperado:**
  - 1 indicador `price_level` marcando borde de rango (VAH, VAL, prev_high, prev_low)
  - 1 indicador `volume_regime` o `market_structure` confirmando rango (no trending)
- **Entry trigger:**
  - 1 indicador `orderflow_event` de rechazo (absorción, trapped en el extremo)
- **Optional:**
  - Divergencias CVD / OI, depth walls en el otro extremo
- **Posición:** `base_pct: 0.75`, `per_extra_optional: 0.25`, `max_pct: 1.5`

#### `breakout_confirmation`

> Operar el rompimiento confirmado de un nivel previo con respaldo de volumen y flujo.

- **Horizonte:** intraday / intraday_long
- **Required esperado:**
  - 1 indicador `price_level_event` (`breakout_confirmed`, no solo `tap`)
  - 1 indicador `volume_regime` en estado SURGE/EXPLOSIVE
- **Entry trigger:**
  - El propio breakout confirmado actúa como trigger en esta estructura
- **Optional:**
  - Confirmación de `orderflow_momentum` direccional, OI expandiéndose
- **Filtros anti-trampa:**
  - `price_{}_breakout_false == false` como required implícito
- **Posición:** `base_pct: 1.0`, `per_extra_optional: 0.3`, `max_pct: 2.0`

### 5.2 Cómo se suma un arquetipo nuevo

1. Definir entrada en `archetypes.yaml` (o código equivalente) con: nombre, descripción, `horizon_profile`, `required_spec`, `optional_spec`, `position_sizing_defaults`, `compatible_families`, `incompatible_families`.
2. Agregar tests: 1 happy + 1 violación.
3. Listo — el selector lo incluye automáticamente en el round-robin.

---

## 6. Pipeline de generación — paso a paso

### 6.1 Flujo completo de una iteración

1. **Selección de arquetipo.** `ArchetypeSelector` elige el siguiente arquetipo (round-robin en v2.0, config-driven vía `LLMRunConfig` si el usuario fija uno).
2. **Filtrado del catálogo.** `filter_catalog_for_archetype(semantic_catalog, archetype)` devuelve solo los indicadores válidos para ese arquetipo. Típicamente reduce de ~110 a ~25-40 indicadores.
3. **Construcción del prompt.** `PromptBuilder v2` arma:
   - **Sección 1:** Arquetipo objetivo (nombre, descripción, estructura esperada).
   - **Sección 2:** Catálogo filtrado con metadata semántica completa (no solo nombres).
   - **Sección 3:** Reglas de compatibilidad traducidas a lenguaje natural.
   - **Sección 4:** 2-3 ejemplos de estrategias semánticamente correctas para ese arquetipo.
   - **Sección 5:** Feedback de iteraciones previas (si aplica).
4. **Llamada al LLM.** Vía `LLMProvider` existente (Anthropic u OpenCodeZen según config).
5. **Parseo.** `ResponseParser` extrae YAML — sin cambios mayores respecto a v1.
6. **Validación en cadena:**
   - a. **Sintáctica** — `strategy_validator.py` (existente). Schema correcto, nombres reales.
   - b. **Semántica** — `semantic_validator.py` (nuevo). Reglas R1-R7.
   - c. **Match con arquetipo** — estructura cumple `required_spec` del arquetipo.
7. **Decisión:**
   - ✅ Pasa todo → entra al `GeneratorEngine` para backtest + fitness + storage.
   - ❌ Falla semántica o arquetipo → se arma mensaje de feedback estructurado (regla violada + indicadores ofensores) y se reintenta. Máximo 2 reintentos.
   - ❌ Supera reintentos → se marca como `rejected` con razón en log, se descarta y se pasa al siguiente ciclo.

### 6.2 Feedback estructurado al LLM en retry

Cuando una estrategia falla validación semántica, el retry NO es "intentá de nuevo". Se le dice al LLM exactamente qué regla violó:

```
La estrategia generada viola la regla R2:
- Indicadores "delta_accum_24bars_4h" y "cvd_4h" están en required_conditions.
- Ambos son family=orderflow_momentum, horizon=macro_context → redundantes.
- Elegí UNO de los dos y, si querés confirmación adicional, usá un indicador
  de otra family (ej: positioning, volume_regime).
Regenerá la estrategia manteniendo el arquetipo momentum_continuation.
```

Esto convierte el retry en un loop de aprendizaje dentro de la misma llamada, no en ruleta.

---

## 7. Contratos de integración

### 7.1 Archivos nuevos

| Ruta | Responsabilidad |
|------|-----------------|
| `backend/llm/semantic_catalog.yaml` | Metadata semántica de todos los indicadores |
| `backend/llm/semantic_catalog.py` | Loader, validación del YAML al arrancar, API de consulta |
| `backend/signals/semantic_validator.py` | Validador R1-R7 + `SemanticValidationResult` |
| `backend/generator/llm_designer/archetypes.py` | Definición + selector + filtro de catálogo por arquetipo |
| `backend/generator/llm_designer/archetypes.yaml` | Declaración de arquetipos (data-driven) |

### 7.2 Archivos modificados

| Ruta | Cambio |
|------|--------|
| `backend/generator/llm_designer/PromptBuilder` | Reescrito para inyectar arquetipo + catálogo filtrado + reglas + ejemplos |
| `backend/generator/llm_designer/StrategyIterator` | Integra selector, filtrado y cadena de validación |
| `backend/generator/llm_designer/ContextManager` | Pasa el arquetipo elegido a lo largo del ciclo |
| `backend/api/generator_routes.py` | Endpoint para listar arquetipos + opcionalmente fijar uno por run |

### 7.3 Lo que NO cambia

- `IndicatorRegistry` sigue siendo la fuente de verdad runtime. El catálogo semántico **referencia** nombres del registry, no los reemplaza.
- `GeneratorEngine`, `Combinator`, `Fitness`, `GeneratorStorage` — siguen igual. El generator semántico produce la MISMA estructura YAML que antes, solo con mejor contenido.
- `LLMProvider` (Anthropic, OpenCodeZen) — sin cambios.
- Motor de Señales y Backtester — transparentes al cambio. Siguen evaluando YAMLs con la misma lógica.

### 7.4 Compatibilidad hacia atrás

Las estrategias YAML generadas por v1 siguen siendo válidas para el Motor de Señales. El rediseño NO rompe YAMLs existentes. El validador semántico es nuevo y solo corre sobre generaciones nuevas del LLM — las estrategias manuales en `backend/signals/strategies/` no son forzadas a pasar por él (aunque se recomienda).

---

## 8. Configuración (`LLMRunConfig`)

Campos nuevos esperados:

```python
class LLMRunConfig(BaseModel):
    # ... campos existentes ...

    # NUEVOS
    archetype: Optional[str] = None
    # None = round-robin entre todos los arquetipos disponibles.
    # "momentum_continuation" = fijar uno solo para todo el run.

    semantic_validation: bool = True
    # Si False, desactiva el validador semántico (modo legacy / debug).

    max_semantic_retries: int = 2
    # Reintentos con feedback antes de marcar rechazada.

    reject_on_warning: bool = False
    # Si True, WARNINGS también bloquean (modo estricto).
```

---

## 9. Observabilidad

### 9.1 Logs por generación

Cada estrategia generada loguea (nivel INFO, español):

- Arquetipo elegido
- Tamaño del catálogo filtrado (cuántos indicadores quedan)
- Resultado de cada validación (sintáctica, semántica, arquetipo)
- Si hubo retry: regla violada + indicador ofensor
- Veredicto final: `accepted` / `rejected` + razón

### 9.2 Métricas exportables

Endpoint `GET /api/generator/stats` (extender el existente):

- Tasa de aceptación semántica (% que pasa el validador)
- Tasa de retry (cuántas requirieron reintento, cuántas superaron el límite)
- Distribución de generaciones por arquetipo
- Top reglas violadas (cuál falla más → oportunidad de mejora del prompt)

---

## 10. Roadmap de implementación

> Orden estricto — cada fase depende de la anterior. Ver prompts self-contained por fase en el prompt bundle de diseño.

| Fase | Entregable | Duración estimada |
|------|-----------|-------------------|
| 1. Auditoría | Reporte del estado actual del catálogo v1 | corta |
| 2. Diseño del schema | Schema semántico + arquetipos definidos en markdown | corta |
| 3. Poblado del catálogo | `semantic_catalog.yaml` con los ~110 indicadores | media |
| 4. Validador semántico | `semantic_validator.py` + tests de reglas R1-R7 | media |
| 5. Arquetipos | `archetypes.py` + filtro de catálogo + tests | corta |
| 6. Integración | PromptBuilder v2 + StrategyIterator + retry loop | media |
| 7. Verificación | Generación real + métricas + análisis cualitativo | corta |

---

## 11. Criterios de éxito

El rediseño cumple el objetivo si, sobre un set de ≥20 estrategias generadas:

1. **≥80% pasan validación semántica** sin retry (vs baseline v1 donde la mayoría pasa sintáctica pero violaría R1-R7).
2. **≥60% completan backtest fast sin errores** de indicadores incompatibles.
3. **Análisis cualitativo a mano** de 5 estrategias muestra: tesis identificable, horizontes coherentes, sin redundancia semántica, triggers en su lugar correcto.
4. **Distribución equilibrada por arquetipo** — ningún arquetipo concentra >50% de las generaciones (indicaría catálogo filtrado demasiado desbalanceado).

Si 3 de 4 criterios se cumplen, v2 queda como default y v1 se deprecia.

---

## 12. Riesgos conocidos

| Riesgo | Mitigación |
|--------|-----------|
| Catálogo filtrado por arquetipo deja <10 indicadores → LLM tiene poco margen | Revisar en fase 3. Si ocurre, relajar `compatible_families` del arquetipo o poblar families faltantes. |
| Reglas R1-R7 son demasiado estrictas → 90% de generaciones rechazadas | Start con R1, R2, R3 como ERROR y el resto como WARNING. Subir a ERROR solo con evidencia. |
| Costo de API sube por retries | Límite duro de 2 retries. Si tasa de retry >40%, el problema es el prompt, no el LLM — iterar sobre prompt. |
| Metadata del catálogo queda desactualizada cuando se agregan indicadores nuevos | Test de integridad al arrancar: todo indicador del `IndicatorRegistry` debe tener entrada en `semantic_catalog.yaml`. Falla el arranque si no. |
| Arquetipos muy rígidos → estrategias hijas de v2 son monótonas | Mantener `optional` con grados de libertad amplios. El rigor va en `required`, no en toda la estrategia. |

---

## 13. Fuera de alcance (v2.0)

- **Selección inteligente de arquetipo** — en v2.0 es round-robin o manual. Más adelante se podría elegir el arquetipo en función del régimen de mercado actual (trending → momentum, range → mean_reversion, etc.).
- **Reescritura de estrategias legacy** — las YAMLs manuales en `backend/signals/strategies/` no se migran automáticamente. Siguen válidas.
- **Fitness semántico** — el `Fitness` sigue evaluando por métricas de backtest. No se agrega un score por "calidad semántica" todavía. Si R1-R7 pasan, se asume semánticamente OK.
- **Integración con AI Analysis Engine** — el Módulo AI sigue siendo independiente. Ver [`AI_MODULE.md`](AI_MODULE.md) — no hay ni habrá conexión entre AI Analysis y el generator.
