# Sistema de Convergencia de Indicadores — RTB-Flow v1.0

> **Reemplaza:** `SCORECARD_AND_DECISION_LOGIC.md` (sistema Scorecard + P1/P2/P3 + Conviction Score)
>
> Este documento describe en profundidad el nuevo sistema de evaluación del Motor de Señales: convergencia directa de indicadores, required/optional conditions, y position sizing basado en convergencia.

---

## 1. Filosofía

RTB-Flow v1.0 toma decisiones de trading basándose en la **convergencia directa de indicadores**, no en scores abstractos o sistemas de pesos.

La premisa: cuando múltiples indicadores independientes convergen en la misma dirección, la probabilidad de un trade exitoso aumenta. En vez de asignar pesos P1/P2/P3 y calcular un "Conviction Score", el sistema evalúa condiciones binarias (verdadero/falso) y requiere que un número mínimo de ellas sean verdaderas simultáneamente.

### 1.1 ¿Por qué se eliminó el sistema anterior?

El antiguo sistema (Scorecard + P1/P2/P3 + Conviction Score) tenía problemas:

1. **Complejidad oculta:** 5 gates eliminatorios, reglas de ascenso P2→P1, caso contrário de 3 niveles
2. **Pocos niveles de convicción:** 5 niveles (CS 1-5) eran insuficientes para expresar la fuerza real de una señal
3. **Scorecard binario:** 5 ítems con Scorecard 0-5 limitaba la granularidad
4. **Configuración manual difícil:** umbrales de percentil, hysteresis, pesos — muchas variables para calibrar

El nuevo sistema es:
- **Más simple:** solo required (AND) + optional (N de M)
- **Más expresivo:** convergence score continuo vs CS 1-5 discreto
- **Position sizing automático:** basado en cuántas condiciones opcionales se cumplieron

---

## 2. Estructura de una Estrategia

### 2.1 Required Conditions (AND)

Todas las condiciones `required` deben cumplirse para generar una señal. Son los indicadores core que definen la tesis del trade. Si cualquiera falla, no hay señal.

```yaml
required_conditions:
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Delta acum 24 barras 4H positivo"

  - module: "orderflow"
    indicator: "absorption_sell_count"
    timeframe: "4h"
    operator: ">="
    value: 2
    description: "Absorción vendedora confirmada (≥2 huellas)"
```

**¿Por qué required?**
- Definen la tesis del trade
- Si el delta no está a favor, no hay trade — sin importar qué digan los opcionales
- Son el filtro primario contra señales falsas

### 2.2 Optional Conditions (N de M)

Las condiciones `optional` son indicadores de soporte que añaden confianza. Se requiere que al menos `min_required` de las `M` opcionales se cumplan.

```yaml
optional_conditions:
  min_required: 2
  conditions:
    - module: "general"
      indicator: "price_above_vwap_session"
      operator: "=="
      value: true
      description: "Precio sobre VWAP de sesión"

    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
      description: "Sat on bid confirmando soporte"

    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 50
      description: "Delta spike comprador 5m"

    - module: "depth"
      indicator: "dom_imbalance_pct"
      operator: ">"
      value: 30
      description: "DOM imbalance alcista (>30)"
```

**Ejemplo de evaluación:**

| Escenario | opcionales cumplidas | min_required | Resultado |
|-----------|---------------------|--------------|-----------|
| VWAP ✅, sat_on_bid ✅, delta ✅, DOM ✅ | 4 | 2 | ✅ Pasa |
| VWAP ✅, sat_on_bid ❌, delta ✅, DOM ❌ | 2 | 2 | ✅ Pasa (justo en el mínimo) |
| VWAP ✅, sat_on_bid ❌, delta ❌, DOM ❌ | 1 | 2 | ❌ No pasa |
| VWAP ❌, sat_on_bid ❌, delta ❌, DOM ❌ | 0 | 2 | ❌ No pasa |

### 2.3 Position Sizing (basado en convergencia)

El tamaño de la posición se calcula a partir del **convergence score**:

```yaml
position_size:
  base_pct: 1.0        # Tamaño base cuando se cumplen solo el mínimo de opcionales
  per_extra_optional: 0.25  # Incremento por cada opcional extra cumplida sobre el mínimo
  max_pct: 2.5         # Tope máximo de riesgo por trade
```

**Fórmula:**

```
extras = max(0, optional_passed - min_required)
size_pct = base_pct + (extras * per_extra_optional)
size_pct = min(size_pct, max_pct)
```

**Ejemplos:**

| Escenario | base | per_extra | min_req | opcionales | extras | size |
|-----------|------|-----------|---------|------------|--------|------|
| Mínimo | 1.0% | 0.25% | 2 | 2 | 0 | **1.0%** |
| 1 extra | 1.0% | 0.25% | 2 | 3 | 1 | **1.25%** |
| 2 extras | 1.0% | 0.25% | 2 | 4 | 2 | **1.5%** |
| 3 extras | 1.0% | 0.25% | 2 | 5 | 3 | **1.75%** |
| Tope | 1.0% | 0.25% | 2 | 6 | 4 → capped | **2.5%** |

**¿Por qué este sistema?**
- Más convergencia = posición más grande (más confianza)
- Escala suavemente, no hay saltos discretos como CS 1→5
- El tope protege contra sobre-posición en señales aparentemente perfectas

---

## 3. Cómo Funciona la Evaluación

### 3.1 Flujo completo

```
┌─────────────────────────────────────────────────────────────┐
│                    evaluate(now_ms)                          │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
              ┌───────────────────────────────┐
              │  ContextEvaluator.evaluate()  │
              │  ¿Caché válido?              │
              │  ¿Mismo período 4H?          │
              └───────────────────────────────┘
                        │              │
                       SÍ             NO
                        │              │
                        ▼              ▼
              ┌──────────────┐  ┌────────────────────────┐
              │ Return cached│  │ _calculate_context()   │
              │ ContextState │  │ - MarketMode.classify  │
              │ (O(1))      │  │ → Cache + Return       │
              └──────────────┘  └────────────────────────┘
                                         │
                                         ▼
                      ┌──────────────────────────────────────┐
                      │   TriggerEvaluator.evaluate_strategy()│
                      └──────────────────────────────────────┘
                                         │
                    ┌────────────────────┼────────────────────┐
                    ▼                    ▼                    ▼
            ┌───────────────┐    ┌──────────────┐    ┌─────────────────┐
            │ Required:     │    │ Optional:    │    │ Market Mode     │
            │ ALL must pass │    │ N of M pass? │    │ allows signal?  │
            └───────────────┘    └──────────────┘    └─────────────────┘
                    │                    │                    │
                   ALL                  N>=min              allowed
                    │                    │                    │
                    └────────────────────┼────────────────────┘
                                         ▼
                              ┌──────────────────┐
                              │     SIGNAL       │
                              │ LONG / SHORT     │
                              │ convergence_score│
                              │ = required_passed│
                              │   + optional_passed
                              └──────────────────┘
```

### 3.2 Decisión de señal

```
signal = HOLD

if market_mode not in allowed_modes:
    return HOLD

if all_required_met AND optional_check_passed:
    signal = LONG/SHORT (según direction de estrategia)
    convergence_score = required_passed_count + optional_passed_count
```

### 3.3 Convergence Score

El convergence score es la suma de todas las condiciones cumplidas:

```
convergence_score = len(required_conditions_passed) + len(optional_conditions_passed)
```

**Ejemplo:**
- 2 required cumplidas + 4 opcionales cumplidas (de 5 opcionales, min=2)
- convergence_score = 2 + 4 = 6

El convergence score se usa para:
1. Position sizing (fórmula en sección 2.3)
2. Logging y debugging (saber cuánta convergencia tenía la señal)
3. Análisis post-trade (correlación entre convergence_score y win_rate)

---

## 4. Market Mode como Filtro

El Market Mode es un filtro macro que se evalúa en el ContextEvaluator:

| Market Mode | Descripción | Acción |
|-------------|-------------|--------|
| `TRENDING_BULLISH` | HH+HL en 4H, tendencia alcista confirmada | Permite LONG, filtra SHORT |
| `TRENDING_BEARISH` | LH+LL en 4H, tendencia bajista confirmada | Permite SHORT, filtra LONG |
| `RANGE` | Precio entre VAH y VAL | Operar en extremos solo |
| `TRANSITION` | OI Squeeze o divergencia CVD detectada | Mayor precaución, requerir más opcionales |

### 4.1 Cómo afecta el Market Mode

```python
# En TriggerEvaluator.evaluate_strategy()
if market_mode not in strategy.allowed_market_modes:
    return SignalDirection.HOLD
```

**Estrategias deben especificar qué market modes permiten:**

```yaml
allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE
```

---

## 5. Cómo Diseñar una Estrategia

### Paso 1: Identificar la tesis del trade

¿Qué evento específico debe ocurrir para que esta estrategia tenga ventaja?

**Ejemplo:** "Quiero entrar largo cuando hay absorción vendedora en 4H con delta positivo y el precio está sobre VWAP."

### Paso 2: Seleccionar indicadores required

Los required definen la tesis. Deben ser:
- Indicadores que Cambian lentamente (contexto macro)
- Imposibles de cumplir sin que haya setups real

**Regla:** 2-3 required es un buen balance. Menos = señal muy frecuente. Más = señal muy rara.

### Paso 3: Seleccionar indicadores optional

Los optional son confirmaciones adicionales. Deben ser:
- Indicadores que cambian más rápido (ejecución)
- Independientes entre sí (no correlated)

**Regla:** 3-6 optional con min_required de 2-3. Si min_required es igual a len(optional), es effectively AND de todo.

### Paso 4: Configurar position sizing

**Ejemplo para estrategia conservadora:**
```yaml
position_size:
  base_pct: 0.5        # Muy pequeño al inicio
  per_extra_optional: 0.25
  max_pct: 1.5
```

**Ejemplo para estrategia agresiva:**
```yaml
position_size:
  base_pct: 1.5
  per_extra_optional: 0.5
  max_pct: 4.0
```

---

## 6. Ejemplo Completo: VWAP Breakout Long

### Thesis

Cuando el precio rompe el VWAP de sesión con absorción vendedora confirmada en 4H y delta spike en 5m, buscar entradas largas.

### YAML Completo

```yaml
name: "vwap_breakout_long"
version: "1.0"
direction: "LONG"

allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE
  - TRANSITION

required_conditions:
  # Thesis core: absorción vendedora 4H indica que hay comprador institucional
  - module: "orderflow"
    indicator: "absorption_sell_count"
    timeframe: "4h"
    operator: ">="
    value: 2
    description: "Absorción vendedora 4H (≥2 huellas)"

  # Thesis: delta acumulado 24 barras positivo confirma presión compradora
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Delta acum 24 barras 4H positivo"

optional_conditions:
  min_required: 2
  conditions:
    # Precio sobre VWAP confirma sesgo alcista
    - module: "general"
      indicator: "price_above_vwap_session"
      operator: "=="
      value: true
      description: "Precio sobre VWAP de sesión"

    # Sat on bid confirma soporte institucional
    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
      description: "Sat on bid activo"

    # Delta spike 5m confirma momentum de corto plazo
    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 50
      description: "Delta spike comprador 5m (>50 BTC)"

    # DOM imbalance confirma presión compradora
    - module: "depth"
      indicator: "dom_imbalance_pct"
      operator: ">"
      value: 25
      description: "DOM imbalance comprador (>25%)"

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5

exit_config:
  trailing: structure
  tp1_close_pct: 50
  context_invalidation: true
  max_hold_seconds: 1800
  stop_loss_pct: 1.0
  take_profit_1_pct: 2.0
  take_profit_2_pct: 3.5
```

### Escenarios de Convergence Score

| Escenario | Required | Optional | Convergence | Position |
|-----------|----------|----------|-------------|----------|
| Mínimo válido | 2/2 ✅ | 2/4 | 4 | 1.0% |
| Bueno | 2/2 ✅ | 3/4 | 5 | 1.25% |
| Excelente | 2/2 ✅ | 4/4 | 6 | 1.5% |
| Todos | 2/2 ✅ | 4/4 | 6 | 1.5% (capped) |
| Sin optional | 2/2 ✅ | 1/4 | 3 | 0% (no pasa min_required) |

---

## 7. Migración desde el Sistema Anterior

### 7.1 Conceptos anteriores → nuevos

| Sistema Anterior | Sistema Nuevo | Notas |
|------------------|---------------|-------|
| Scorecard (5 ítems binarios) | `required_conditions` (AND) | Scorecard se eliminó. La funcionalidad de sesgo macro ahora está en required conditions |
| P1/P2/P3 weights | `required` + `optional` | Required = P1 mandatory. Optional = P2/P3 como grupo con min_required |
| Conviction Score (1-5) | `convergence_score` | Score continuo = required_passed + optional_passed |
| Caso contrário (W/M/S) | Market Mode filtering | El caso contrário se eliminó. Market Mode actúa como filtro de dirección |
| Position sizing por CS | `position_size` con fórmula | CS 1-5 → curva discreta. Convergence → curva continua |

### 7.2 Ejemplo de traducción

**YAML Antiguo (P1/P2/P3):**
```yaml
entry_conditions:
  - indicator: "delta_accum_24bars_4h"
    weight: "P1"
    layer: "context"
  - indicator: "absorption_sell_cluster_4h"
    weight: "P1"
    layer: "context"
  - indicator: "price_above_vwap_session"
    weight: "P2"
    layer: "trigger"
  - indicator: "sat_on_bid"
    weight: "P3"
    layer: "trigger"
min_conviction_score: 2
```

**YAML Nuevo (Convergencia):**
```yaml
required_conditions:
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
  - module: "orderflow"
    indicator: "absorption_sell_cluster"
    timeframe: "4h"
    operator: "=="
    value: true

optional_conditions:
  min_required: 1
  conditions:
    - module: "general"
      indicator: "price_above_vwap_session"
      operator: "=="
      value: true
    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

---

## 8. Limitaciones del Sistema

| Limitación | Descripción | Mitigación |
|------------|-------------|------------|
| Sin pesos diferenciados | Todos los indicadores pesan igual | Usar required vs optional para jerarquía |
| Optional todos o nada | Dentro del grupo optional, todas pesan igual | Separar en múltiples estrategias si se necesita jerarquía |
| Market Mode limitado | Solo 4 modos | Usar required conditions para filtrar sub-condiciones |

---

## 9. Recomendaciones

### 9.1 Configuración de position sizing

**Fase de validación (paper trading):**
```yaml
position_size:
  base_pct: 0.5
  per_extra_optional: 0.125
  max_pct: 1.0
```

**Fase de producción (escalado gradual):**
```yaml
position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

**Criterio para escalar:** WR > 55% + PF > 1.5 + sample > 100 trades en paper trading (Paso 9).

### 9.2 Número de condiciones

| Tipo | Recomendación | Razón |
|------|---------------|-------|
| Required | 2-3 | Suficiente para definir tesis sin ser demasiado restrictivo |
| Optional | 3-5 | Buen balance entre confirmación y frecuencia |
| min_required | 2 o ceil(N/2) | Mínimo 2, o la mitad de los opcionales |

### 9.3 Timeframe mixing

**Patrón recomendado: required en timeframes altos, optional en bajos**

```
required_conditions: 4H (contexto macro)
optional_conditions: 5m/15m/realtime (ejecución)
```

Esto asegura que:
- La tesis macro es estable (no cambia cada 5 segundos)
- La confirmación de ejecución es oportuna

---

## 10. Documentación Relacionada

- `manual/ENTRY_DESIGN.md` — Cómo diseñar entradas ganadoras
- `docs/SIGNAL_ENGINE.md` — Detalle técnico del motor de señales
- `backend/signals/STRATEGY_DESIGN.md` — Diseño de estrategias YAML

---

*Documento generado: 2 de abril 2026*
*Versión: RTB-Flow v1.0*
*Reemplaza: SCORECARD_AND_DECISION_LOGIC.md (Protocolo Trading BTC v2.5)*
