# Diseño de Entradas para Estrategias de Trading

> **RTB-Flow v1.0 — Guía Práctica para Crear Estrategias Ganadoras**
>
> Este documento enseña cómo diseñar condiciones de entrada (entries) con ventaja competitiva real. Cubrimos la filosofía, los patrones, los errores comunes, y cómo pensar como un trader algorítmico profesional.

---

## 1. Filosofía de una Entrada

### 1.1 ¿Qué es una entrada con ventaja?

Una entrada con ventaja (edge) es aquella donde la probabilidad de éxito es **mayor al 50%** o donde el **beneficio esperado** supera el riesgo.

```
Edge = (Win Rate × Avg Win) - (Loss Rate × Avg Loss)

Si Edge > 0 → La estrategia tiene ventaja
Si Edge < 0 → La estrategia pierde dinero a largo plazo
```

### 1.2 Los 3 elementos de una entrada perfecta

Toda entrada должна tener estos 3 elementos:

| Elemento | Descripción | Ejemplo |
|---------|-------------|---------|
| **1. Contexto** | ¿Por qué el mercado está configurado para moverse? | Required conditions en 4H + Market Mode |
| **2. Trigger** | ¿Qué eventо specific desencadena la entrada? | Optional conditions cumplidas (N de M) |
| **3. Confirmación** | ¿Qué confirma que no es un fakeout? | min_required de opcionales cumplidas |

### 1.3 La trampa del "indicador perfecto"

**Error principiante:** Buscar el indicador o combinación perfecta que de señales 100% acertadas.

**Realidad:** No existe. El objetivo es tener un **edge estadístico**, no perfección.

```
Ejemplo de edge pequeño pero real:
  - Win Rate: 52%
  - Avg Win: $150
  - Avg Loss: $100
  - Edge = (0.52 × 150) - (0.48 × 100) = $78 por trade

  Con 100 trades: $7,800 de expectativa positiva
```

---

## 2. Arquitectura de una Entrada en RTB-Flow

### 2.1 Las dos capas: Context y Trigger

En RTB-Flow, toda entrada tiene dos capas temporales:

```
┌─────────────────────────────────────────────────────────────┐
│ CONTEXT LAYER (4H) — ¿Por qué el mercado debería moverse?    │
│ Se evalúa SOLO al cierre de cada vela 4H                  │
│                                                             │
│ • Market Mode (TRENDING/RANGE/TRANSITION)                   │
│ • Required conditions (condiciones core de la tesis)         │
└─────────────────────────────────────────────────────────────┘
                           ↓
                    ¿Contexto permite?
                           ↓
┌─────────────────────────────────────────────────────────────┐
│ TRIGGER LAYER (5s-5m) — ¿Cuándo entrar exactamente?       │
│ Se evalúa cada 5-60 segundos                              │
│                                                             │
│ • Required conditions de ejecución                          │
│ • Optional conditions (N de M)                             │
│ • Convergence score → position sizing                       │
└─────────────────────────────────────────────────────────────┘
```
┌─────────────────────────────────────────────────────────────┐
│ CONTEXT LAYER (4H) — ¿Por qué el mercado debería moverse?    │
│ Se evalúa SOLO al cierre de cada vela 4H                  │
│                                                             │
│ • Market Mode (TRENDING/RANGE/TRANSITION)                   │
│ • Required conditions (condiciones core de la tesis)         │
└─────────────────────────────────────────────────────────────┘
                           ↓
                    ¿Contexto permite?
                           ↓
┌─────────────────────────────────────────────────────────────┐
│ TRIGGER LAYER (5s-5m) — ¿Cuándo entrar exactamente?       │
│ Se evalúa cada 5-60 segundos                              │
│                                                             │
│ • Required conditions de ejecución                          │
│ • Optional conditions (N de M)                             │
│ • Convergence score → position sizing                       │
└─────────────────────────────────────────────────────────────┘
                           ↓
                    ¿Required + min_required opcionales?
                           ↓
                         → ENTRADA ←
```

### 2.2 Ejemplo de Arquitectura Completa

```
Estrategia: sweep_continuation_long

CONTEXT (4H):
  → Required: delta acum 24 bars > 0 (sesgo alcista)
  → Mercado en TRENDING_BULLISH o RANGE

TRIGGER (5m):
  → Required: sweep_detected == true + sweep_direction == UP
  → Optional: delta_current_5m > 0 (min 2 de 4)
  → Optional: nearest_bid_wall != null (hay soporte)

ENTRY:
  → Se entra en la continuación alcista post-sweep
```

---

## 3. Tipos de Patrones de Entrada

### 3.1 Clasificación por tipo de evento

| Patrón | Descripción | Ejemplo |
|--------|-------------|---------|
| **Momentum** | El precio explota en una dirección con volumen | Delta spike + burst |
| **Reversal** | El precio revierte desde un nivel | Absorption + rejection |
| **Continuation** | El precio continúa después de un sweep | Sweep continuation |
| **Breakout** | El precio rompe una consolidación | Exhaustion + breakout |
| **Fade** | Entrar contra el movimiento agresivo | Absorption fade |

### 3.2 Patrón MOMENTUM

#### Concepto

El precio tiene un movimiento direccional explosivo con volumen. La entrada se toma **en la dirección del momentum**.

#### Condiciones típicas

```
CONTEXT:
  - Required: delta_ratio_24bars_4h > 0 (sesgo alcista)
  - Market Mode: TRENDING_BULLISH o RANGE

TRIGGER:
  - Required: aggressive_burst_detected == true
  - Optional: delta_current_5m > threshold (spike)
  - Optional: aggressive_whale_dominance == BUY
```

#### Ejemplo completo de diseño

```yaml
# Estrategia: momentum_explosion_long
name: "momentum_explosion_long"
direction: "LONG"
allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE

required_conditions:
  # CONTEXT (¿Por qué debería subir?)
  - module: "orderflow"
    indicator: "delta_ratio_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Sesgo alcista 24 barras 4H"

  - module: "orderflow"
    indicator: "aggressive_burst_detected"
    operator: "=="
    value: true
    description: "Burst de ballenas confirmado"

optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 80
      description: "Delta spike comprador 5m"

    - module: "orderflow"
      indicator: "aggressive_whale_dominance"
      operator: "=="
      value: "BUY"
      description: "Ballenas dominadas compradoras"

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

#### ¿Por qué funciona este patrón?

```
Secuencia lógica:
1. Contexto: El mercado tiene sesgo alcista (delta_ratio > 0)
2. Trigger: Un spike de delta (>80 BTC) aparece
3. Confirmación: Ballenas están aggressando compradoras (burst)
4. Entrada: El momentum es real, no ruido

Psicología del mercado:
  → Ballenas compraron → Они moverán el precio arriba
  → El spike de delta confirma que hay presión compradora real
  → El burst confirma que no es un movimiento único
```

### 3.3 Patrón REVERSAL

#### Concepto

El precio revierte desde un nivel de soporte/resistencia. La entrada se toma **contra la dirección anterior**.

#### Condiciones típicas

```
CONTEXT:
  - Required: absorption_sell_cluster_4h == true (vendedores siendo absorbidos)
  - Required: delta_ratio_24bars > 0 (sesgo no completamente bajista)

TRIGGER:
  - Required: passive_absorption_active == true
  - Required: level_rejection_long == true (rechazo alcista)
  - Optional: sat_on_bid == true
```

#### Ejemplo completo de diseño

```yaml
# Estrategia: reversal_long
name: "reversal_long"
direction: "LONG"
allowed_market_modes:
  - RANGE
  - TRANSITION

required_conditions:
  # CONTEXT (¿Por qué debería revertir?)
  - module: "orderflow"
    indicator: "absorption_sell_cluster"
    timeframe: "4h"
    operator: "=="
    value: true
    description: "Absorción vendedora en 4H"

  - module: "orderflow"
    indicator: "delta_ratio_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Sesgo no completamente bajista"

  # TRIGGER (¿Cuándo revertir?)
  - module: "depth"
    indicator: "passive_absorption_active"
    operator: "=="
    value: true
    description: "Absorción pasiva activa"

  - module: "orderflow"
    indicator: "level_rejection_long"
    operator: "=="
    value: true
    description: "Rechazo alcista en nivel"

optional_conditions:
  min_required: 1
  conditions:
    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
      description: "Sat on bid confirming soporte"

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

#### ¿Por qué funciona este patrón?

```
Secuencia lógica:
1. Contexto: Hay absorción vendedora (compradores grandes absorbsvn ventas)
2. Trigger: La absorción pasiva confirma que hay comprador institucional
3. Confirmación: El nivel rechaza el precio (level_rejection_long)
4. Entrada: Los vendedores fueron absorbidos, el precio debe subir

Psicología del mercado:
  → Vendedores hitearonSupport pero no pudieron romperlo
  → Hay un comprador grande (sat_on_bid) protegiendo el nivel
  → El rechazo confirma que los vendedores agotaron su fuerza
```

### 3.4 Patrón SWEEP CONTINUATION

#### Concepto

Un sweep barre la liquidez (stops) y el precio revierte rápidamente en la dirección opuesta.

#### Condiciones típicas

```
CONTEXT:
  - Required: oi_alignment_4h != BEARISH (no OI bearish)

TRIGGER:
  - Required: sweep_detected == true + sweep_direction == UP
  - Required: aggressive_burst_detected == true
  - Optional: delta_current_5m > 0
  - Optional: nearest_bid_wall != null (soporte existe)
```

#### Ejemplo completo de diseño

```yaml
# Estrategia: sweep_continuation_long
name: "sweep_continuation_long"
direction: "LONG"
allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE
  - TRANSITION

required_conditions:
  # CONTEXT (¿Por qué no es un fakeout?)
  - module: "orderflow"
    indicator: "oi_alignment"
    timeframe: "4h"
    operator: "!="
    value: "BEARISH"
    description: "OI no explícitamente bearish"

  # TRIGGER (¿Qué pasó con el sweep?)
  - module: "orderflow"
    indicator: "sweep_detected"
    operator: "=="
    value: true
    description: "Sweep detectado"

  - module: "orderflow"
    indicator: "sweep_direction"
    operator: "=="
    value: "UP"
    description: "Sweep resuelto alcista"

  - module: "orderflow"
    indicator: "aggressive_burst_detected"
    operator: "=="
    value: true
    description: "Burst confirmando movimiento"

optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 0
      description: "Delta positivo post-sweep"

    - module: "depth"
      indicator: "nearest_bid_wall"
      operator: "!="
      value: null
      description: "Wall de soporte existe"

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

#### ¿Por qué funciona este patrón?

```
Secuencia lógica:
1. Un sweep bajista limpió los stops por debajo del mercado
2. Pero los compradores institucionales absorbieron las liquidaciones
3. El burst de ballenas confirma que hay presión compradora real
4. El wall de bid (nearest_bid_wall) muestra que hay soporte
5. El precio debería continuar al alza después del sweep

Psicología del mercado:
  → Los shorts fueron liquidados en el sweep
  → Esos shorts ahora deben comprar para cerrar (más presión compradora)
  → El sweep fue una "compra de pánico" que exhaustó a los vendedores
  → La continuación alcista tiene fuel de las liquidaciones shorts
```

### 3.5 Patrón BREAKOUT

#### Concepto

El precio rompe una consolidación con volumen. La entrada se toma **en la dirección del breakout**.

#### Condiciones típicas

```
CONTEXT:
  - Required: delta_ratio_24bars_4h > 0 (sesgo alcista)
  - Required: exhaustion_above == true (sin resistencia arriba)

TRIGGER:
  - Required: stacking_dominant == BID
  - Required: stacking_near_price == true
  - Optional: delta_current_5m > threshold
```

#### Ejemplo completo de diseño

```yaml
# Estrategia: breakout_long
name: "breakout_long"
direction: "LONG"
allowed_market_modes:
  - TRENDING_BULLISH
  - TRANSITION

required_conditions:
  # CONTEXT (¿Por qué debería romper?)
  - module: "orderflow"
    indicator: "delta_ratio_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Sesgo alcista 4H"

  - module: "depth"
    indicator: "exhaustion_above"
    operator: "=="
    value: true
    description: "Exhaustion arriba (sin resistencia)"

  # TRIGGER (¿Está rompiendo?)
  - module: "depth"
    indicator: "stacking_dominant"
    operator: "=="
    value: "BID"
    description: "Stacking dominante en bids"

  - module: "depth"
    indicator: "stacking_near_price"
    operator: "=="
    value: true
    description: "Stacking cerca del precio"

optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 50
      description: "Delta confirmando breakout"

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

### 3.6 Patrón ABSORPTION FADE

#### Concepto

Entrar contra un movimiento agresivo que está siendo absorbido. Es el patrón más "contra" porque operas contra el flujo.

#### Condiciones típicas

```
CONTEXT:
  - Required: absorption_sell_cluster_4h == true
  - Required: delta_ratio_24bars_4h > 0

TRIGGER:
  - Required: passive_absorption_active == true
  - Optional: oi_longs_entering_1h == true
  - Optional: sat_on_bid == true
```

---

## 4. Cómo Diseñar Condiciones de Entrada

### 4.1 El proceso de diseño

```
PASO 1: Definir el patrón
  → ¿Qué evento espero?
  → ¿En qué dirección?

PASO 2: Diseñar el CONTEXT (required conditions)
  → ¿Por qué el mercado debería moverse en esa dirección?
  → ¿Qué indicadores son ABSOLUTAMENTE necesarios?

PASO 3: Diseñar el TRIGGER (optional conditions)
  → ¿Qué me confirma que el evento ocurrió?
  → ¿Qué me confirma que no es fakeout?
  → ¿Cuántas de estas quiero requerir (min_required)?

PASO 4: Configurar position sizing
  → ¿Qué base_pct? ¿Cuánto per_extra_optional?
  → ¿Cuál es el max_pct?

PASO 5: Validar con backtest
  → ¿La estrategia genera trades suficientes?
  → ¿El edge es real o estadística?
```

### 4.2 Reglas de oro para condiciones

#### Regla 1: Required conditions definen la tesis

```
❌ MAL:
  - Required: condition_1 (demasiado débil)
  - Required: condition_2 (demasiado débil)
  → La tesis no es sólida

✅ BIEN:
  - Required: absorption_sell_cluster == true
  - Required: delta_ratio_24bars > 0
  → La tesis tiene 2 pilares sólidos
```

#### Regla 2: Optional conditions son confirmaciones

```
❌ MAL:
  - Optional: todas las condiciones, min_required = len(conditions)
  → Es effectively required de todo, muy restrictivo

✅ BIEN:
  - Optional: 4 condiciones, min_required: 2
  → Permite flexibilidad mientras mantiene calidad
```

#### Regla 3: Usar timeframes correctamente

```
❌ MAL:
  - Required: delta_5m > 50 ( timeframe bajo en required)
  → Required cambia cada 5 minutos, no es tesis macro

✅ BIEN:
  - Required: delta_ratio_24bars_4h > 0 (4H para macro)
  - Optional: delta_current_5m > 50 (5m para ejecución)
  → 4H para tesis, 5m para trigger
```

#### Regla 4: El trigger debe ser específico

```
❌ MAL:
  - Optional: delta_current_5m > 0
  → Casi cualquier momento puede cumplir esto

✅ BIEN:
  - Optional: delta_current_5m > 80
  → Threshold filtra solo spikes significativos
```

### 4.3 Ejemplo: Diseñando una estrategia desde cero

**Objetivo:** Crear una estrategia de "sweep fade" donde el precio hace un sweep bajista y revierte con absorción compradora.

#### PASO 1: Definir el patrón

```
Patrón: Sweep Fade Long
Evento: Precio barre mínimos (sweep bajista)
Dirección: LONG (reversión del sweep)
```

#### PASO 2: Diseñar el Context (required conditions)

```
¿Qué necesito para confirmar que es un sweep real y no un breakout bearish?

1. Required: absorption sell cluster en 4H (los vendedores están siendo absorbidos)
2. Required: OI no bearish (si OI está cayendo + precio cayendo = momentum real, no reversal)
```

#### PASO 3: Diseñar el Trigger (optional conditions)

```
¿Qué me dice que el sweep terminó y el precio va a revertir?

1. Required: sweep_detected == true + sweep_direction == UP (el sweep se resolvió al alza)
2. Required: passive_absorption_active == true (hay comprador institucional)
3. Optional: sat_on_bid == true (el comprador está cerca del precio)
4. Optional: delta_current_5m > 0 (momentum confirmando)
```

#### PASO 4: Configurar position sizing

```
base_pct: 1.0 (tamaño base cuando se cumple el mínimo)
per_extra_optional: 0.25 (incremento por cada opcional extra)
max_pct: 2.5 (tope máximo)
```

#### PASO 5: Escribir el YAML

```yaml
name: "sweep_fade_long"
version: "1.0"
direction: "LONG"

allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE
  - TRANSITION

required_conditions:
  # CONTEXT
  - module: "orderflow"
    indicator: "absorption_sell_cluster"
    timeframe: "4h"
    operator: "=="
    value: true
    description: "Absorción vendedora cluster 4H"

  - module: "orderflow"
    indicator: "oi_alignment"
    timeframe: "4h"
    operator: "!="
    value: "BEARISH"
    description: "OI no bearish"

  # TRIGGER
  - module: "orderflow"
    indicator: "sweep_detected"
    operator: "=="
    value: true
    description: "Sweep detectado"

  - module: "orderflow"
    indicator: "sweep_direction"
    operator: "=="
    value: "UP"
    description: "Sweep resuelto alcista"

  - module: "depth"
    indicator: "passive_absorption_active"
    operator: "=="
    value: true
    description: "Absorción pasiva activa"

optional_conditions:
  min_required: 1
  conditions:
    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
      description: "Sat on bid confirming soporte"

    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 0
      description: "Delta positivo post-sweep"

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

---

## 5. Errores Comunes en Diseño de Entradas

### 5.1 Sobre-optimización

**Error:** Crear una estrategia con 20 condiciones que encaja perfectamente en datos históricos pero no generalize.

```
❌ MAL:
  - 20 required_conditions con valores exactos de backtest
  - min_required = 10 (casi nunca entra)
  → Sobre-optimizado = curva de equity indah

✅ BIEN:
  - 2-3 required conditions con rangos razonables
  - 3-5 optional conditions con min_required = 2
  → Robustez > perfección histórica
```

### 5.2 Condiciones contradictorias

**Error:** Poner condiciones que se oponen, eliminando todas las entradas.

```
❌ MAL:
  - required: delta_current_5m > 100
  - optional: delta_current_5m < 50
  → Estas condiciones son mutuamente excluyentes!
  → Nunca se cumplirán simultáneamente

✅ BIEN:
  - required: delta_current_5m > 80
  - optional: absorption_buy_cluster_5m == true
  → Condiciones complementarias, no contradictorias
```

### 5.3 Ignorar el contexto

**Error:** Diseñar estrategias sin required conditions de contexto macro.

```
❌ MAL:
  - optional: delta_current_5m > 50
  - optional: aggressive_burst_detected == true
  → Entra en CUALQUIER momento, sin importar el contexto
  → Puede entrar en máximos absolutos

✅ BIEN:
  - required: delta_ratio_24bars_4h > 0 (sesgo alcista)
  - optional: delta_current_5m > 50 + burst
  → Solo entra cuando el contexto macro favorece
```

### 5.4 No filtrar por market mode

**Error:** Usar la misma estrategia en todos los modos de mercado.

```
❌ MAL:
  allowed_market_modes:
    - TRENDING_BULLISH
    - TRENDING_BEARISH
    - RANGE
    - TRANSITION
  → La estrategia funciona diferente en cada modo

✅ BIEN:
  allowed_market_modes:
    - TRENDING_BULLISH  # Solo en tendencia alcista
    - RANGE            # Y en rango (para fades en extremos)
```

### 5.5 Confundir required con optional

**Error:** Poner todas las condiciones en required (AND) cuando deberían ser opcionales.

```
❌ MAL:
  required_conditions:
    - absorption_sell_cluster == true
    - delta_ratio_24bars > 0
    - sat_on_bid == true
    - delta_current_5m > 50
  → Todas las condiciones son required, muy restrictivo
  → Pocas entradas generadas

✅ BIEN:
  required_conditions:
    - absorption_sell_cluster == true
    - delta_ratio_24bars > 0
  optional_conditions:
    min_required: 1
    conditions:
      - sat_on_bid == true
      - delta_current_5m > 50
  → Required define la tesis, optional añade confianza
```

---

## 6. Cómo Validar si una Entrada tiene Edge

### 6.1 Métricas a revisar

| Métrica | Qué mide | Mínimo para considerar |
|---------|----------|----------------------|
| **Win Rate** | % de trades winners | > 40% |
| **Profit Factor** | Relación avg win / avg loss | > 1.0 |
| **Expectancy** | (WR × AvgWin) - (LR × AvgLoss) | > 0 |
| **Sharpe Ratio** | Retorno ajustado por riesgo | > 0.5 |
| **Max Drawdown** | Peor racha | < 20% |
| **Trade Count** | Cantidad de señales | > 30 |

### 6.2 El test de robustéz

Una estrategia tiene edge real si pasa estas pruebas:

```
TEST 1: Múltiples períodos
  → Probar en Ene-Feb, Feb-Mar, Mar-Abr
  → Si funciona en todos = edge real
  → Si solo funciona en uno = luck

TEST 2: Múltiples modos de mercado
  → Probar en TRENDING vs RANGE vs TRANSITION
  → Si funciona en 2+ modos = edge real
  → Si solo en uno = condicion delimitada

TEST 3: Sensibilidad de parámetros
  → Cambiar thresholds ±20%
  → Si el resultado no cambia drásticamente = robusta
  → Si cambia mucho = sobre-optimizada
```

### 6.3 Ejemplo de análisis de resultados

```
Backtest results (90 días):

Estrategia: sweep_continuation_long

Overall:
  - Trades: 47
  - Win Rate: 53.2%
  - Profit Factor: 1.34
  - Net Profit: $1,247
  - Max Drawdown: 8.3%

Por período:
  - Ene: +$420 (22 trades, WR 54%)
  - Feb: +$380 (15 trades, WR 50%)
  - Mar: +$447 (10 trades, WR 55%)

Análisis:
  ✅ Consistent en todos los períodos
  ✅ WR > 50% en todos
  ✅ PF > 1.0 en todos
  ✅ DD < 10% en todos

  → La estrategia tiene EDGE REAL
```

---

## 7. Plantillas de Estrategias

### 7.1 Plantilla: Momentum Breakout

```yaml
name: "momentum_breakout_{direction}"
version: "1.0"
direction: "LONG"  # o SHORT

allowed_market_modes:
  - TRENDING_BULLISH  # o TRENDING_BEARISH para SHORT
  - TRANSITION

required_conditions:
  # CONTEXT (sesgo macro)
  - module: "orderflow"
    indicator: "delta_ratio_24bars"
    timeframe: "4h"
    operator: ">"  # o "<" para SHORT
    value: 0

  # TRIGGER (momentum)
  - module: "orderflow"
    indicator: "aggressive_burst_detected"
    operator: "=="
    value: true

optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 80

    - module: "orderflow"
      indicator: "aggressive_whale_dominance"
      operator: "=="
      value: "BUY"  # o "SELL" para SHORT

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

### 7.2 Plantilla: Reversal

```yaml
name: "reversal_{direction}"
version: "1.0"
direction: "LONG"

allowed_market_modes:
  - RANGE
  - TRANSITION

required_conditions:
  # CONTEXT (absorción)
  - module: "orderflow"
    indicator: "absorption_sell_cluster"
    timeframe: "4h"
    operator: "=="
    value: true

  # TRIGGER (reversión)
  - module: "depth"
    indicator: "passive_absorption_active"
    operator: "=="
    value: true

  - module: "orderflow"
    indicator: "level_rejection_long"  # o level_rejection_short
    operator: "=="
    value: true

optional_conditions:
  min_required: 1
  conditions:
    - module: "depth"
      indicator: "sat_on_bid"  # o sat_on_offer
      operator: "=="
      value: true

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

### 7.3 Plantilla: Sweep Continuation

```yaml
name: "sweep_continuation_{direction}"
version: "1.0"
direction: "LONG"

allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE
  - TRANSITION

required_conditions:
  # CONTEXT (filtro negativo)
  - module: "orderflow"
    indicator: "oi_alignment"
    timeframe: "4h"
    operator: "!="
    value: "BEARISH"  # o "BULLISH" para SHORT

  # TRIGGER (sweep)
  - module: "orderflow"
    indicator: "sweep_detected"
    operator: "=="
    value: true

  - module: "orderflow"
    indicator: "sweep_direction"
    operator: "=="
    value: "UP"  # o "DOWN" para SHORT

  - module: "orderflow"
    indicator: "aggressive_burst_detected"
    operator: "=="
    value: true

optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 0

    - module: "depth"
      indicator: "nearest_bid_wall"  # o nearest_ask_wall
      operator: "!="
      value: null

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

---

## 8. El Proceso de Iteración

### 8.1 Ciclo de diseño

```
┌─────────────────────────────────────────────────────────────┐
│ 1. DISEÑAR                                                   │
│    → Crear YAML con patrón seleccionado                      │
│    → Definir required + optional conditions                  │
│    → Configurar position sizing                              │
└─────────────────────────────────────────────────────────────┘
                           ↓
┌─────────────────────────────────────────────────────────────┐
│ 2. BACKTESTEAR                                              │
│    → Correr en modo fast (1-3 meses)                       │
│    → Revisar métricas básicas (WR, PF, trades)              │
└─────────────────────────────────────────────────────────────┘
                           ↓
              ┌───────────────────────────────┐
              │ ¿ trades < 10 ?              │
              │   → Relajar min_required     │
              │   → Bajar thresholds optionals│
              └───────────────────────────────┘
                           ↓
┌─────────────────────────────────────────────────────────────┐
│ 3. ANALIZAR                                                 │
│    → Revisar equity curve                                   │
│    → Analizar winners vs losers                             │
│    → Identificar patrones de error                          │
└─────────────────────────────────────────────────────────────┘
                           ↓
              ┌───────────────────────────────┐
              │ ¿ PF < 1.0 ?               │
              │   → Las exits son malas     │
              │   → O las entradas son malas│
              └───────────────────────────────┘
                           ↓
┌─────────────────────────────────────────────────────────────┐
│ 4. ITERAR                                                   │
│    → Ajustar thresholds                                     │
│    → Agregar/quitar conditions                             │
│    → Ajustar min_required / base_pct                       │
└─────────────────────────────────────────────────────────────┘
                           ↓
                         VOLVER A 2
```

### 8.2 Guía de ajustes

| Problema | Solución |
|----------|----------|
| Pocos trades (< 10) | Bajar `min_required` a 1, o relajar thresholds de opcionales |
| Muchos trades pero PF < 1.0 | Las exits están mal, revisar trailing y SL |
| WR bajo (< 40%) | Las entradas son prematuras, esperar más confirmación |
| DD alto (> 20%) | SL muy ajustado, aumentarlo 0.1-0.2% |
| Resultados inconsistentes entre períodos | La estrategia depende del período, agregar filtros en required |

---

## 9. Conclusión: Principios de una Entrada Ganadora

### 9.1 Los 5 principios

| # | Principio | Descripción |
|---|-----------|-------------|
| 1 | **Contexto primero** | Nunca entrar sin saber por qué el mercado debería moverse |
| 2 | **Trigger específico** | El trigger debe ser un evento concreto, no una condición genérica |
| 3 | **Confirma, no anticipa** | Esperar confirmación antes de entrar |
| 4 | **Menos es más** | 4-6 condiciones bien elegidas > 20 condiciones forzadas |
| 5 | **Valida con datos** | Todo threshold debe estar respaldado por backtest |

### 9.2 Checklist pre-backtest

```
Antes de correr backtest, verificar:

□ ¿El pattern tiene sentido lógico?
□ ¿El context (required) justifica la dirección?
□ ¿El trigger (optional) es específico y medible?
□ ¿Las condiciones no son contradictorias?
□ ¿Required vs optional refleja la importancia real?
□ ¿Los market modes son apropiados para el patrón?
□ ¿El cooldown es razonable (300-600s)?
□ ¿El SL es alcanzable pero no muy ajustado?
□ ¿position_size tiene sentido (base, per_extra, max)?
```

### 9.3 La mentalidad correcta

```
❌ "Quiero encontrar la estrategia perfecta que gane siempre"

✅ "Quiero encontrar una estrategia con edge estadístico
   que me dé una expectativa positiva a largo plazo"

❌ "Si backtestea bien, es una buena estrategia"

✅ "Si backtestea bien + es robusta + tiene sentido lógico,
   puede ser una buena estrategia"

❌ "Puedo diseñar una estrategia sin estudiar los datos"

✅ "El diseño viene primero, la validación después,
   y la iteración es infinita"
```

---

## 10. Próximos Pasos

### Para convertirte en experto:

1. **Estudia los documentos** CONVERGENCE_SYSTEM y INDICATOR_MODULES
2. **Lee las estrategias existentes** en `backend/signals/strategies/`
3. **Crea 3 estrategias propias** usando las plantillas
4. **Backtestea cada una** en modo fast
5. **Analiza los resultados** con las métricas de la sección 6
6. **Itera** según la guía de ajustes de la sección 8
7. **Cuando tengas PF > 1.2 y WR > 45%**, pasa a modo precise

### Documentos recomendados para continuar:

- `docs/EXIT_DESIGN.md` — Cómo diseñar exits que protejan ganancias
- `docs/STRATEGY_PATTERNS.md` — Análisis de estrategias existentes
- `docs/STRATEGY_VALIDATION.md` — Cómo validar si una estrategia tiene edge real

---

*Documento generado: 26 de marzo 2026*
*Versión: RTB-Flow v1.0*
