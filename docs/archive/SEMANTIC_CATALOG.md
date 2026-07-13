# Catálogo Semántico — RTB-Flow v1.0

> **⚠️ ARCHIVADO — unificado en `docs/LLM_GENERATOR.md`.** Se conserva por historia.

Referencia completa del catálogo semántico de indicadores usado por el LLM Generator.

---

## Qué es el catálogo semántico

El archivo `backend/llm/semantic_catalog.yaml` es la capa de **metadata de trading** que
complementa al catálogo runtime (el `IndicatorRegistry` cargado en memoria durante el backend).

Cada entrada corresponde a exactamente un indicador del sistema (cobertura 1:1 exhaustiva).
Provee información que el runtime no tiene: **por qué** es útil un indicador, **en qué contexto**
tiene sentido, con qué otros indicadores es compatible o incompatible, y a qué **familia semántica**
pertenece. Esta metadata es la que permite al LLM Generator construir estrategias coherentes en
lugar de combinar indicadores al azar.

---

## Catálogo runtime vs catálogo semántico

| Aspecto | Catálogo runtime (`IndicatorRegistry`) | Catálogo semántico (`semantic_catalog.yaml`) |
|---------|----------------------------------------|----------------------------------------------|
| **Fuente** | Python — indicadores activos en memoria | YAML estático en disco |
| **Tamaño** | ~743 indicadores usables (varía según modo de backtest y warm-up) | ~1.238 entradas (cubre modos fast+precise+full) |
| **Qué sabe** | Nombre, módulo, tipo de dato, disponibilidad por modo de backtest | Family, horizon, role_hint, thresholds típicos, incompatibilidades, contexto requerido |
| **Para qué sirve** | Validación sintáctica: verificar que el indicador exista y pueda correr | Filtrado por arquetipo + validación semántica R01-R08 |
| **Quién lo consume** | `validate_strategy_dict_strict()` en el worker subprocess | `ArchetypeSpec`, `SemanticValidator`, `PromptBuilder v2` |
| **Actualización** | Automática cuando el backend arranca | Manual — editar el YAML y hacer deploy |

**Principio clave:** el runtime dice **qué puede correr**; el semántico dice **qué tiene sentido combinar**.
Ambos son necesarios. Una estrategia puede pasar la validación sintáctica (el indicador existe)
pero fallar la semántica (mezcla horizontes, usa un trigger como filtro permanente, etc.).

---

## Estructura de una entrada

```yaml
orderflow:
  - name: "delta_accum_24bars_5m"       # Nombre exacto del indicador runtime
    horizon: scalping                   # CERRADO: scalping|intraday|intraday_long|macro_context|macro
    family: orderflow_momentum          # CERRADO: ver lista completa abajo
    role_hint: either                   # CERRADO: trigger|filter|context|either
    data_type: float                    # float|bool|str|int|dict|list
    semantic_description: >
      Delta acumulado de las últimas N barras cerradas en 5m (ventana ≈8h).
      El indicador más confiable de sesgo neto del periodo.
    typical_thresholds:                 # Opcional — valores orientativos para el LLM
      bullish: "> 0"
      strongly_bullish: "> 500"
      bearish: "< 0"
    interpretation: >
      Positivo creciente = acumulación sostenida. Negativo decreciente = distribución.
    incompatible_with: [cvd_5m]         # Opcional — indicadores que NO deben combinarse con este
    requires_context: [delta_ratio_5m]  # Opcional — indicadores que añaden contexto necesario
```

### Campos obligatorios

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `name` | string | Nombre exacto del indicador tal como aparece en el `IndicatorRegistry` |
| `horizon` | enum | Escala temporal del indicador (ver tabla de horizontes) |
| `family` | enum | Familia semántica (ver lista completa) |
| `role_hint` | enum | Rol sugerido en una estrategia |
| `data_type` | string | Tipo Python del valor que devuelve el indicador |
| `semantic_description` | text | Descripción en lenguaje de trading |

### Campos opcionales

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `typical_thresholds` | dict | Valores orientativos de operación (informativo para el LLM) |
| `interpretation` | text | Cómo interpretar el valor en contexto de trading |
| `incompatible_with` | list | Indicadores que NO deben combinarse (redundancia o contradicción) |
| `requires_context` | list | Indicadores complementarios que añaden valor cuando se combinan |

---

## Horizonte (`horizon`) — Valores cerrados

| Valor | Timeframes | Rol en el sistema |
|-------|-----------|-------------------|
| `scalping` | 5m, 15m | Señales de entry/exit de corta duración |
| `intraday` | 15m, 1h | Sesgo para el día operativo |
| `intraday_long` | 1h | Intradía con más contexto (día completo) |
| `macro_context` | 4h | Filtro de contexto semanal |
| `macro` | 1D | Contexto mensual — solo para AI Analysis Engine |

**Reglas de horizonte del validador semántico:** **R03** exige que al menos una
`required_condition` tenga `horizon` scalping o intraday (RTB-Flow prioriza operativa rápida).
**R07** emite una advertencia cuando todos los required conocidos son macro/macro_context/intraday_long
— la estrategia sería demasiado lenta para el timing de entrada.

---

## Familias semánticas (`family`) — Valores cerrados

| Familia | Módulo(s) | Indicadores representativos |
|---------|-----------|------------------------------|
| `orderflow_momentum` | orderflow | `delta_5m`, `delta_accum_24bars_5m`, `delta_ratio_5m`, `cvd_5m`, `cvd_change_5m` |
| `orderflow_reversal` | orderflow | `absorption_buy_detected_5m`, `absorption_sell_detected_5m`, `trapped_longs_active_5m`, `trapped_shorts_active_5m` |
| `orderflow_event` | orderflow | `oi_longs_exiting_5m`, `oi_shorts_entering_5m`, `sweep_buy_detected_5m`, `imbalance_buy_5m` |
| `volume_regime` | general | `volume_5m_regime`, `volume_5m_unusual`, `volume_5m_increasing`, `volume_5m_percentile` |
| `trade_activity` | general | `trades_5m_regime`, `trades_5m_vol_divergence`, `trades_5m_unusual` |
| `vwap_position` | general | `price_above_vwap_session`, `price_above_vwap_daily`, `vwap_distance_pct` |
| `price_level` | general | `price_high_daily_breakout`, `price_low_weekly_tap`, `price_prev_high_daily`, `price_high_weekly_breakout_false` |
| `volume_profile` | general | `vpoc`, `vah`, `val`, `price_above_vpoc`, `poc_distance_pct` |
| `positioning` | general | `net_ls_ratio`, `net_trend_1h`, `net_trend_4h`, `net_divergence`, `net_percentile_7d` |
| `open_interest` | general | `oi_change_1h_pct`, `oi_change_4h_pct`, `oi_trend_1h`, `oi_divergence`, `oi_flush` |
| `depth_liquidity` | depth | `bid_ask_ratio`, `dom_imbalance`, `wall_bid_size`, `wall_ask_size`, `ltht_ratio` |
| `depth_manipulation` | depth | `spoofing_detected`, `layering_detected`, `pulling_bids_detected`, `stacking_asks_detected` |
| `market_structure` | general | `market_mode`, `bar_stats_4h_*` |

---

## `role_hint` — Valores cerrados

| Valor | Significado | Uso en YAML de estrategia |
|-------|-------------|---------------------------|
| `trigger` | Señal de entrada accionable — evento puntual | `required_conditions` o `optional_conditions` con operadores `==` en booleanos |
| `filter` | Confirma o descarta el trigger — estado sostenido | `required_conditions` para filtros de sesgo |
| `context` | Información macro — no activa por sí solo | Solo como `optional_conditions` de soporte |
| `either` | Puede usarse como trigger O filtro según el arquetipo | Flexible — el LLM elige según el diseño |

**Regla R01** del validador semántico: los indicadores con `role_hint: trigger` NO deben
mezclarse con otras `required_conditions` (ej: `absorption_buy_detected_5m == True` junto a
otras required es incorrecto — es un evento puntual que debe ir en `optional_conditions`).
**Excepción:** un único trigger como **sola** required_condition (modo mono-trigger), donde
el trigger ES la tesis, sí está permitido. Además, ningún `role_hint: context` puede ir en
`required_conditions` (**R06**).

---

## Secciones del YAML

El catálogo tiene tres secciones de primer nivel, correspondientes a los módulos del backend:

```yaml
orderflow:   # backend/indicators/orderflow/ — Módulo 3.1
  - name: ...

general:     # backend/indicators/general/ — Módulo 3.0
  - name: ...

depth:       # backend/indicators/depth/ — Módulo 3.2
  - name: ...
```

Solo los indicadores de `orderflow` y `general` están disponibles en modo `fast` y `precise`.
Los de `depth` requieren modo `full` (datos del `DepthHFRecorder`).

---

## Familias requeridas por arquetipo (RA01)

El validador de arquetipo `RA01` (`backend/generator/llm_designer/archetypes.py`) verifica que
el YAML cumpla con las `required_families` del arquetipo activo. Si no se satisface, la
iteración se rechaza con `fail_semantic` y el LLM recibe feedback para corregir.

| Arquetipo | `required_families` (deben estar en required_conditions) | `forbidden_families` |
|-----------|----------------------------------------------------------|----------------------|
| `momentum_continuation` | `orderflow_momentum` (scalping/intraday) + `volume_regime` | `orderflow_reversal`, `depth_manipulation` |
| `mean_reversion_rejection` | `orderflow_reversal` (scalping/intraday) + `vwap_position` | `market_structure` |
| `breakout_confirmation` | `price_level` (scalping) + `orderflow_event` | `orderflow_reversal`, `depth_manipulation` |
| `positioning_squeeze_continuation` | `positioning` + `orderflow_reversal` | `market_structure` |

**Ejemplo:** Para `momentum_continuation`, el YAML debe tener al menos un indicador de
`orderflow_momentum` (como `delta_accum_24bars_5m > 0`) Y al menos uno de `volume_regime`
(como `volume_5m_percentile >= 75`) en `required_conditions`. Un YAML con solo delta y sin
volumen falla RA01.

---

## Cómo el PromptBuilder usa el catálogo semántico

```
1. Seleccionar arquetipo (round-robin o fijo)
   └── ArchetypeSpec.required_families define el espacio de búsqueda

2. Filtrar catálogo semántico
   └── Solo entradas cuya family esté en required_families + recommended_families del arquetipo
   └── Solo entries con data_type compatible y horizon apropiado

3. Construir el prompt rico
   └── Catálogo filtrado (~30-80 indicadores vs ~743 totales)
   └── Reglas de RA01 explícitas en el system prompt
   └── Ejemplos de winners del run (si memory_mode incluye 'winners')
   └── Lecciones agregadas (si memory_mode incluye 'lessons')
```

El LLM nunca ve el catálogo completo. Siempre recibe el subconjunto relevante para
el arquetipo en curso. Esto reduce drásticamente el espacio de búsqueda y mejora la
tasa de estrategias semánticamente válidas.

---

## Cómo agregar o actualizar indicadores

### Agregar un indicador nuevo

1. **Implementar** el indicador en el módulo Python correspondiente (`general/`, `orderflow/`, `depth/`).
2. **Registrar** en el `IndicatorRegistry` — esto lo agrega al catálogo runtime.
3. **Agregar entrada** en `backend/llm/semantic_catalog.yaml` bajo la sección correcta
   (`orderflow`, `general`, o `depth`):
   ```yaml
   general:
     - name: "mi_indicador_nuevo_5m"
       horizon: scalping
       family: orderflow_momentum  # elegir la familia correcta
       role_hint: filter
       data_type: float
       semantic_description: >
         Descripción en lenguaje de trading.
       interpretation: >
         Cómo interpretar el valor.
   ```
4. **Validar** que el `name` coincida exactamente con la clave en el registry.

### Reglas que NO se pueden violar

- **No inventar indicadores**: El `name` en el YAML semántico debe existir en el runtime.
  Si el LLM genera una estrategia con un indicador que solo está en el semántico pero no
  en el runtime, falla `validate_strategy_dict_strict` (error de validación sintáctica).
- **No cambiar familias cerradas**: Los valores de `family` y `horizon` son enums cerrados.
  Agregar una familia nueva requiere actualizar `archetypes.py` y los arquetipos correspondientes.
- **No editar bloques expandidos**: Los bloques marcados como "generados automáticamente"
  no deben editarse manualmente — los sobreescribe `_gen_catalog.py` en la próxima ejecución.
- **Cobertura 1:1**: Cada indicador del catálogo semántico debe corresponder a exactamente
  un indicador runtime. No agregar entradas para indicadores no implementados.

---

## Ejemplos concretos

### Ejemplo 1: Trigger de momentum scalping

```yaml
- name: "absorption_buy_detected_5m"
  horizon: scalping
  family: orderflow_reversal
  role_hint: trigger
  data_type: bool
  semantic_description: >
    True cuando se detecta absorción compradora en 5m: vendedores agresivos son absorbidos
    por compradores pasivos, precio no baja. Evento puntual.
  interpretation: >
    El mercado rechaza la presión vendedora — posible setup de reversión alcista.
  requires_context: [delta_accum_24bars_5m]
```

**Uso correcto en YAML de estrategia:**
```yaml
optional_conditions:        # ← trigger puntual: va en optional, no en required
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "absorption_buy_detected"
      timeframe: "5m"
      operator: "=="
      value: true
```

### Ejemplo 2: Filtro de sesgo (required_condition)

```yaml
- name: "delta_accum_24bars_5m"
  horizon: scalping
  family: orderflow_momentum
  role_hint: either
  data_type: float
  semantic_description: >
    Delta acumulado de las últimas 96 barras cerradas en 5m (≈8h de sesión).
  typical_thresholds:
    bullish: "> 0"
    strongly_bullish: "> 500"
```

**Uso correcto en YAML de estrategia:**
```yaml
required_conditions:        # ← filtro de sesgo: va en required
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "5m"
    operator: ">"
    value: 0
    description: "Delta acum 8h positivo — sesgo comprador de sesión"
```

### Ejemplo 3: Indicador de contexto macro

```yaml
- name: "net_trend_4h"
  horizon: macro_context
  family: positioning
  role_hint: context
  data_type: str
  semantic_description: >
    Tendencia del ratio Long/Short de Top Traders en 4h via regresión lineal.
    Valores: "rising" | "falling" | "flat".
  interpretation: >
    "rising" = smart money acumulando longs. Solo usar como contexto de soporte.
```

**Uso correcto en YAML de estrategia:**
```yaml
optional_conditions:        # ← contexto macro: nunca en required
  min_required: 1
  conditions:
    - module: "general"
      indicator: "net_trend_4h"
      operator: "=="
      value: "rising"
      description: "Top traders incrementando longs en 4h"
```

### Ejemplo 4: Indicador incompatible

`delta_accum_24bars_5m` y `cvd_5m` son `incompatible_with` entre sí porque capturan
esencialmente la misma señal (flujo neto acumulado) desde ángulos distintos.
Combinarlos en `required_conditions` no añade información y viola R02 (redundancia semántica).

```yaml
# ✗ INCORRECTO — R02 rechaza esto
required_conditions:
  - indicator: "delta_accum_24bars"
    timeframe: "5m"
    operator: ">"
    value: 0
  - indicator: "cvd"      # redundante con delta_accum
    timeframe: "5m"
    operator: ">"
    value: 0
```

---

## Distribución de entradas por familia

| Familia | Entradas | Notas |
|---------|----------|-------|
| `orderflow_momentum` | ~236 | La familia más grande — delta, CVD, ratios por TF |
| `orderflow_reversal` | ~183 | Absorción, trapped, sweeps |
| `orderflow_event` | ~179 | OI exiting/entering, imbalances, sweeps |
| `volume_profile` | ~169 | VPOC, VAH/VAL, distancias, historial |
| `market_structure` | ~75 | bar_stats_4h, OHLCV, market_mode |
| `vwap_position` | ~70 | VWAP session/daily/weekly, distancias |
| `price_level` | ~69 | Breakouts, taps, previous high/low por período |
| `depth_liquidity` | ~66 | DOM, walls, bid/ask ratio (solo modo full) |
| `positioning` | ~51 | Net L/S ratio de Top Traders |
| `volume_regime` | ~50 | Régimen de volumen, spikes, tendencias |
| `trade_activity` | ~40 | Trades por barra, divergencia WHALE/RETAIL |
| `depth_manipulation` | ~38 | Spoofing, layering, pulling (solo modo full) |
| `open_interest` | ~12 | OI change, trend, divergencia, flush |

Total: ~1.238 entradas | Runtime usable en fast/precise: ~743

---

## Archivos relacionados

| Archivo | Rol |
|---------|-----|
| `backend/llm/semantic_catalog.yaml` | Catálogo semántico — fuente de verdad |
| `backend/generator/llm_designer/archetypes.py` | Specs de arquetipos + validador RA01 |
| `backend/signals/semantic_validator.py` | Reglas R01-R08 standalone |
| `backend/generator/llm_designer/indicator_catalog.py` | Convierte registry runtime → formato para el prompt |
| `backend/generator/llm_designer/prompt_builder.py` | Construye el prompt con catálogo filtrado |
| `docs/LLM_GENERATOR.md` | Documentación operacional del LLM Generator |
