# Diseño de Entradas para Estrategias de Trading

> **RTB-Flow v1.0 — Referencia Técnica del Motor de Señales**
>
> Este documento explica cómo funciona la arquitectura completa del motor de señales:
> cómo se estructuran, cargan y evalúan las estrategias; cómo fluyen los indicadores
> hasta producir una decisión de apertura; cómo se gestionan las salidas; y cómo se
> dimensiona cada posición. Al final se incluyen ejemplos reales de estrategias diseñadas.

---

## 1. Visión General del Flujo Completo

Antes de entrar en detalle, este es el flujo de extremo a extremo que recorre cada estrategia
desde que el dato de Binance llega al sistema hasta que se abre (o no) una posición.

```
Binance WebSocket / REST
        │
        ▼
IndicatorRegistry   ← módulos General (3.0), OrderFlow (3.1), Depth (3.2)
        │               actualizan sus valores en tiempo real o en replay
        │
        ▼
SignalEngine.evaluate()  (se ejecuta cada 5 segundos)
        │
        ├─ CAPA 1 ─ ContextEvaluator → MarketModeClassifier
        │           Produce ContextState: market_mode + permisos de dirección
        │           Cacheado hasta el próximo cierre de vela 4H
        │
        ├─ CAPA EXIT ─ ExitManager (si hay posición abierta)
        │              7 mecanismos de salida en prioridad estricta
        │              Si sale → emite Signal CLOSE_LONG/CLOSE_SHORT
        │              Si no sale → fallback a exit_conditions del YAML
        │
        └─ CAPA 2 ─ TriggerEvaluator (solo si NO hay posición abierta)
                    Para cada estrategia:
                      1. ¿El market_mode está en allowed_market_modes?
                      2. ¿Todas las required_conditions = True? (AND)
                      3. ¿Al menos min_required de optional_conditions = True? (N de M)
                    Si todo pasa → Signal LONG/SHORT con position_size_pct calculado
```

Este flujo es **agnóstico al origen de datos**: el mismo código evalúa datos live y datos
de backtest. Solo cambia cómo llegan los datos al IndicatorRegistry.

---

## 2. El IndicatorRegistry: Base de Todo

El `IndicatorRegistry` es el store central de todos los indicadores. Cada módulo
(General, OrderFlow, Depth) registra sus valores ahí. El motor de señales consulta
exclusivamente el registry — nunca habla directamente con los módulos de indicadores.

```python
# Ejemplo: cómo el motor consulta un indicador
value = self.registry.get("orderflow", "delta_accum_24bars_4h")
#                          módulo          nombre del indicador

# El nombre final del indicador combina el campo base + timeframe del YAML:
# indicator: "delta_accum_24bars" + timeframe: "4h" → consulta "delta_accum_24bars_4h"
```

**Dot-notation para indicadores tipo dict:**
Algunos indicadores retornan dicts (ej: `oi_divergence`, `oi_flush`). Para acceder a
un campo interno se usa notación punto en el YAML:

```yaml
indicator: "oi_divergence.signal"   # extrae oi_divergence["signal"]
module: "orderflow"
operator: "=="
value: "TREND_CONFIRM"
```

---

## 3. Capa 1 — Contexto 4H (ContextEvaluator + MarketModeClassifier)

### 3.1 ¿Qué hace el ContextEvaluator?

Produce un `ContextState` que contiene el `market_mode` actual y los permisos de
dirección precalculados (`long_context_allowed`, `short_context_allowed`).

**Protocolo de caché crítico:**

```
Primera vez o nuevo período 4H → recalcula → cachea ContextState
Mismo período 4H              → retorna caché en O(1) sin recalcular

Boundaries Binance (UTC): 00:00 | 04:00 | 08:00 | 12:00 | 16:00 | 20:00
```

El cierre de vela 4H fuerza el recálculo inmediato vía `engine.on_period_close("4h")`.
Esto garantiza que el siguiente ciclo de 5s ya usa el nuevo contexto.

### 3.2 ¿Cómo funciona el MarketModeClassifier?

El clasificador lee indicadores del registry y produce uno de 4 modos:

| Modo | Condición de activación |
|------|------------------------|
| `TRANSITION` | `oi_squeeze_4h == True` OR `cvd_divergence_4h` in ("BULLISH", "BEARISH") |
| `TRENDING_BULLISH` | HH+HL en últimas 3 velas 4H AND ≥2 cierres sobre VWAP |
| `TRENDING_BEARISH` | LH+LL en últimas 3 velas 4H AND ≥2 cierres bajo VWAP |
| `RANGE` | Precio dentro de VAH/VAL del Volume Profile 4H |

**Inputs del clasificador:**

```python
bar_stats_4h_history  → para detectar HH/HL y LH/LL (estructura de velas 4H)
vwap_session          → VWAP de sesión
vah_4h / val_4h       → extremos del Volume Profile 4H
ohlcv_4h_close        → precio actual de la vela 4H
oi_squeeze_4h         → señal de squeeze de Open Interest
cvd_divergence_4h     → divergencia Cumulative Delta vs Precio en 4H
```

**Prioridad de clasificación:** TRANSITION > TRENDING_BULLISH > TRENDING_BEARISH > RANGE.
Si ninguna condición se cumple, el clasificador mantiene el modo anterior.

### 3.3 ¿Por qué el contexto 4H es obligatorio?

El contexto 4H es el **prefiltro macro** antes de evaluar cualquier condición de entrada.
Si el `market_mode` no está en la lista `allowed_market_modes` de la estrategia,
el TriggerEvaluator retorna HOLD directamente sin evaluar ninguna condición trigger.
Esto evita que una estrategia diseñada para tendencias alcistas se active en mercado bajista.

```
market_mode = TRENDING_BEARISH
allowed_market_modes = [TRENDING_BULLISH, RANGE]

→ Resultado: HOLD inmediato. No se evalúa ninguna condición.
```

---

## 4. Capa 2 — Triggers (TriggerEvaluator)

El `TriggerEvaluator` evalúa las condiciones de cada estrategia usando el `ContextState`
ya cacheado. Se ejecuta cada 5 segundos. La lógica es:

1. Verificar que el contexto 4H siga válido (no expirado ni stale)
2. Pre-filtrar por `allowed_market_modes` — si el modo actual no está en la lista: HOLD
3. Evaluar `required_conditions` — **todas** deben ser True (AND lógico)
4. Evaluar `optional_conditions` — al menos `min_required` deben ser True (N de M)
5. Si pasa todo → emitir señal LONG/SHORT y calcular SL, TP y position size

### 4.1 Operadores disponibles

El sistema soporta 6 operadores para comparar indicadores contra valores:

| Operador | Descripción | Ejemplo de uso |
|----------|-------------|---------------|
| `>` | mayor que | `delta_current_5m > 100` |
| `<` | menor que | `delta_ratio_24bars_4h < 0` |
| `>=` | mayor o igual | `oi_percentile_24h >= 70` |
| `<=` | menor o igual | `volume_5m_zscore <= 2.0` |
| `==` | igual | `sweep_detected == true` |
| `!=` | distinto | `oi_divergence.signal != "BEARISH"` |

---

## 5. Estructura del YAML de Estrategia

### 5.1 Esquema completo

```yaml
# ── Identificación ──────────────────────────────────────────────────────────
name: "Nombre_Descriptivo_Estrategia"   # Identificador único (sin espacios)
version: "2.0"
description: "Descripción breve del patrón y su lógica"
direction: "LONG"                        # "LONG" | "SHORT"
enabled: true                            # false = estrategia desactivada

# ── Configuración operativa ─────────────────────────────────────────────────
primary_timeframe: "5m"     # Timeframe principal (informativo, no filtra)
cooldown_seconds: 300       # Tiempo mínimo entre señales de esta estrategia
max_daily_trades: 10        # Límite de operaciones por día UTC

# ── Prefiltro de contexto macro ─────────────────────────────────────────────
allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE

# ── Condiciones de entrada ──────────────────────────────────────────────────
required_conditions:       # TODAS deben ser True (AND lógico)
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "4h"         # → consulta "delta_accum_24bars_4h" en el registry
    operator: ">"
    value: 0
    description: "Delta acumulado 24 barras 4H positivo"

optional_conditions:       # Al menos min_required deben ser True (N de M)
  min_required: 2
  conditions:
    - module: "general"
      indicator: "price_above_vwap_session"
      operator: "=="
      value: true
      description: "Precio sobre VWAP de sesión"

# ── Niveles de precio ───────────────────────────────────────────────────────
stop_loss:
  type: "fixed_pct"         # fixed_pct | below_indicator | atr_multiple
  value: 0.5                # 0.5% bajo el precio de entrada (LONG)

# O bien, usando un indicador de referencia:
# stop_loss:
#   type: "below_indicator"
#   module: "depth"
#   indicator: "nearest_bid_wall"
#   value: 0.1              # fallback si el indicador no existe
#   offset_pct: 0.1         # % de seguridad bajo el nivel

take_profit:
  type: "rr_ratio"          # rr_ratio | fixed_pct | indicator_level
  value: 2.0                # 2× el riesgo (R:R 1:2)

take_profit_2:              # Opcional — cierra el remanente después de TP1
  type: "rr_ratio"
  value: 3.0

# ── Dimensionamiento de posición ────────────────────────────────────────────
position_size:
  sizing_mode: "convergence"     # "convergence" | "fixed_usd"
  base_pct: 5.0                  # % del capital cuando se cumplen condiciones mínimas
  per_extra_optional: 2.0        # +% por cada opcional cumplida SOBRE el mínimo
  max_pct: 10.0                  # Tope máximo independiente del convergence score

# Alternativa: monto fijo en USD (ignora el convergence score)
# position_size:
#   sizing_mode: "fixed_usd"
#   fixed_usd_amount: 100.0

# ── Configuración de salidas ─────────────────────────────────────────────────
exit_config:
  trailing:
    enabled: true
    type: "structure"       # structure | percentage | breakeven
    activation_rr: 1.0      # Activar cuando el trade esté en 1×R de ganancia
    use_vpoc: true
    use_swing: true
    offset_pct: 0.05        # Seguridad bajo el nivel estructural (%)
  tp1_close_pct: 50         # Cerrar 50% en TP1, dejar correr el restante
  context_invalidation: true  # Cerrar si el market_mode ya no permite la dirección
  max_hold_seconds: 1800    # Timeout: cerrar si lleva más de 30min abierto
  exit_on_exhaustion: false # Usar exhaustion_signal del Módulo 3.2

# ── Salidas por condiciones de indicadores (complemento del ExitManager) ────
exit_conditions:
  - module: "orderflow"
    indicator: "liq_cascade_active"
    operator: "=="
    value: true
    description: "Cascada de liquidaciones activa"

# ── Tags (clasificación para reportes) ──────────────────────────────────────
tags:
  - momentum
  - orderflow
```

### 5.2 Cómo el YAML se convierte en un objeto Strategy

Al arrancar, `strategy_loader.py` lee cada `.yaml` del directorio
`backend/signals/strategies/` y lo parsea en un objeto `Strategy` de Python.
El `SignalEngine` carga estas estrategias via `load_strategies_from_dir()`.
La validación comprueba que los indicadores referenciados existen en el registry.

```
YAML file
  └─ strategy_loader._load_from_file()
       ├─ Strategy (name, direction, enabled, cooldown_seconds, ...)
       ├─ List[SignalCondition] → required_conditions
       ├─ OptionalConditionsConfig → optional_conditions
       ├─ StopLossConfig → stop_loss
       ├─ TakeProfitConfig → take_profit / take_profit_2
       ├─ PositionSizeConfig → position_size
       ├─ ExitConfig → exit_config (trailing, tp1, contexto, timeout, exhaustion)
       └─ List[ExitCondition] → exit_conditions
```

---

## 6. Niveles de SL y TP: Tipos y Fórmulas

### 6.1 Stop Loss

El SL determina el precio donde se cierra la posición en pérdida. Se calcula al momento
de generar la señal y se almacena en `OpenPosition.current_sl`.

**Tipo `fixed_pct`** — Porcentaje fijo desde el precio de entrada:
```
LONG:  SL = entry × (1 - value/100)     ej: entry=90.000, value=0.5 → SL=89.550
SHORT: SL = entry × (1 + value/100)     ej: entry=90.000, value=0.5 → SL=90.450
```

**Tipo `below_indicator`** — Nivel de un indicador con offset de seguridad:
```
ref = registry.get(module, indicator)   ej: nearest_bid_wall = 89.800
LONG:  SL = ref × (1 - offset_pct/100) → SL = 89.800 × 0.999 = 89.710
SHORT: SL = ref × (1 + offset_pct/100) → SL = 89.800 × 1.001 = 89.890

Fallback si el indicador no existe: SL = entry × (1 - (value + offset_pct)/100)
```

**Tipo `atr_multiple`** — Múltiplo del ATR (implementado como % aproximado):
```
pct = value × 0.3 / 100
LONG:  SL = entry × (1 - pct)
SHORT: SL = entry × (1 + pct)
```

### 6.2 Take Profit

**Tipo `rr_ratio`** — Múltiplo del riesgo (Risk:Reward):
```
risk = abs(entry - stop_loss)
LONG:  TP = entry + risk × value       ej: entry=90.000, SL=89.550, value=2.0 → TP=90.900
SHORT: TP = entry - risk × value
```

**Tipo `fixed_pct`** — Porcentaje fijo desde la entrada:
```
LONG:  TP = entry × (1 + value/100)
SHORT: TP = entry × (1 - value/100)
```

**Tipo `indicator_level`** — Precio de un indicador (VWAP, VPOC, wall):
```
ref = registry.get(module, indicator)
TP = float(ref)   # precio exacto del nivel
```

### 6.3 Risk:Reward calculado

El R:R se calcula y se almacena en el `EvaluationResult` y la señal:
```python
if stop_price and tp_price:
    rr = abs(tp_price - entry) / abs(entry - stop_price)
```

Un R:R mínimo de 1.5 es recomendado para estrategias de scalping (ej: SL=0.5%, TP=0.75%).

---

## 7. Position Sizing: Lógica Completa

### 7.1 Modo Convergencia (por defecto)

El tamaño de la posición crece con la cantidad de condiciones opcionales cumplidas
**por encima del mínimo requerido**:

```python
extra_optionals = max(0, optional_passed - min_required)
size_pct = base_pct + (extra_optionals × per_extra_optional)
size_pct = min(size_pct, max_pct)
```

**Ejemplo concreto:**
```
position_size:
  base_pct: 5.0
  per_extra_optional: 2.0
  max_pct: 10.0

optional_conditions.min_required: 2
optional_conditions.conditions: [A, B, C, D]  ← 4 condiciones disponibles

Escenario 1: 2 opcionales cumplidas (mínimo exacto)
  extra = max(0, 2-2) = 0
  size  = 5.0 + 0×2.0 = 5.0%

Escenario 2: 3 opcionales cumplidas
  extra = max(0, 3-2) = 1
  size  = 5.0 + 1×2.0 = 7.0%

Escenario 3: 4 opcionales cumplidas (todas)
  extra = max(0, 4-2) = 2
  size  = 5.0 + 2×2.0 = 9.0%

Escenario 4: base=5.0, 4 extras, max=10.0
  size = min(5.0 + 3×2.0, 10.0) = min(11.0, 10.0) = 10.0%  ← cappado
```

La lógica del motor: **más confluencia = mayor convicción = más capital asignado**.
Pero el `max_pct` protege contra sobreexposición en condiciones de alta confluencia.

### 7.2 Modo Fixed USD

```yaml
position_size:
  sizing_mode: "fixed_usd"
  fixed_usd_amount: 100.0
```

El motor retorna `-1.0` como `position_size_pct` (señal especial). El simulador
o ejecutor real detecta este valor y usa `fixed_usd_amount` directamente.
Útil para capital pequeño donde los porcentajes serían importes insignificantes.

---

## 8. Sistema de Salidas (ExitManager)

El `ExitManager` evalúa **7 mecanismos de salida en prioridad estricta** en cada
ciclo de 5 segundos mientras hay una posición abierta. El primero que dispara
cierra la posición (total o parcialmente).

### 8.1 Prioridad y lógica de cada mecanismo

```
Orden │ Mecanismo              │ Condición de disparo
──────┼────────────────────────┼────────────────────────────────────────────────────
  1   │ Stop Loss              │ precio cruza current_sl (siempre activo)
  2   │ Take Profit 1          │ precio alcanza tp1_price (solo si !tp1_hit)
  3   │ Take Profit 2          │ precio alcanza tp2_price (solo si tp1_hit)
  4   │ Trailing Stop          │ actualiza SL según estructura/%, verifica hit
  5   │ Invalidación Contexto  │ market_mode ya no permite la dirección
  6   │ Max Hold Time          │ (now_ms - entry_time_ms) / 1000 >= max_hold_seconds
  7   │ Tape Exhaustion        │ exhaustion_signal del Módulo 3.2 (solo en profit)
```

**Importante:** Si `aggTrade` está stale (modo live), solo se permite el mecanismo 5.
Los mecanismos 1-4 y 6-7 requieren precio confiable.

### 8.2 Stop Loss (prioridad 1)

El SL se monitorea en cada ciclo de 5 segundos. Nunca se omite.

```python
# LONG: SL hit cuando el precio cae hasta o bajo el nivel
if direction == "LONG": return price <= current_sl

# SHORT: SL hit cuando el precio sube hasta o sobre el nivel
if direction == "SHORT": return price >= current_sl
```

Cuando el trailing está activo, `current_sl` se mueve y el SL hit se verifica
contra el nivel actualizado (ya no el inicial).

### 8.3 Take Profit Parcial (TP1 → TP2)

El sistema soporta dos take profits con cierre parcial en TP1:

1. **TP1 hit:** Se cierra `tp1_close_pct`% de la posición (default: 50%). La posición
   continúa abierta con el `remaining_pct`% restante. `position.tp1_hit = True`.

2. **TP2 hit:** Solo evalúa si `tp1_hit == True`. Cierra el 100% del remanente.

```
Entrada: 100% de la posición abierta
  → TP1 hit (50% close): 50% cerrado con ganancia, 50% sigue
  → TP2 hit (100% close): el 50% restante cerrado con mayor ganancia
```

### 8.4 Trailing Stop

El trailing se activa cuando el trade ha alcanzado `trailing_activation_rr × R` de ganancia.
Una vez activo, el SL solo puede mejorar — nunca retrocede (invariante garantizado).

**Modo `breakeven`:**
```
Mueve el SL al precio de entrada.
LONG:  new_sl = max(entry_price, current_sl)
SHORT: new_sl = min(entry_price, current_sl)
Úsalo para eliminar el riesgo inicial una vez confirmado el movimiento.
```

**Modo `percentage`:**
```
Calcula el SL como % fijo bajo el watermark máximo alcanzado.
LONG:  new_sl = highest_price × (1 - trailing_pct/100)
SHORT: new_sl = lowest_price × (1 + trailing_pct/100)
El SL nunca baja del nivel previo (solo sube en LONG, solo baja en SHORT).
```

**Modo `structure` (recomendado para scalping):**
```
Candidatos disponibles:
  footprint_vpoc_5m  → VPOC del footprint en 5m
  footprint_vpoc_15m → VPOC del footprint en 15m
  vwap_session       → VWAP de sesión

Para cada candidato:
  LONG:  adjusted = raw_level - (offset_pct/100 × entry_price)
  SHORT: adjusted = raw_level + (offset_pct/100 × entry_price)

Filtros de validez:
  LONG:  adjusted > current_sl  AND  adjusted > entry_price  AND  adjusted < current_price
  SHORT: adjusted < current_sl  AND  adjusted < entry_price  AND  adjusted > current_price

Selección: el más conservador (más alto en LONG, más bajo en SHORT).
Fallback: si no hay candidatos válidos → usa trailing percentage.
```

### 8.5 Invalidación de Contexto

Si `context_invalidation: true` y el `market_mode` cambia a un modo que no está en
`allowed_market_modes`, la posición se cierra al precio de mercado.

```
Estrategia configurada: allowed_market_modes = [TRENDING_BULLISH, RANGE]
Market mode cambia a: TRENDING_BEARISH

→ context.allows_direction("LONG") = False
→ Cierre inmediato con ExitSignal reason="context_invalidation"
```

Este mecanismo actúa como "red de seguridad macro" — si el contexto macro cambió
mientras estabas en posición, el sistema te saca aunque el precio no haya tocado el SL.

### 8.6 Max Hold Time

Configura el tiempo máximo que puede durar una posición. Si se supera, se cierra
al precio de mercado independientemente del P&L.

```
max_hold_seconds: 1800   → scalping (30 min)
max_hold_seconds: 7200   → intradía (2 horas)
max_hold_seconds: 0      → sin límite (no recomendado para scalping)
```

### 8.7 Tape Exhaustion

Solo se activa si `exit_on_exhaustion: true`. Lee `exhaustion_signal` del Módulo 3.2:

```
LONG:  cierra si exhaustion in ("ABOVE", "BOTH")   ← agotamiento en movimiento alcista
SHORT: cierra si exhaustion in ("BELOW", "BOTH")   ← agotamiento en movimiento bajista

Requisito: la posición debe estar en profit.
Si está en pérdida, el SL es quien protege — la exhaustion no cierra en pérdida.
```

### 8.8 Exit Conditions del YAML (complemento)

Después del ExitManager, el engine evalúa `exit_conditions` del YAML como nivel adicional.
Se evalúan con la misma lógica que las condiciones de entrada (operadores sobre indicadores).

```yaml
exit_conditions:
  - module: "orderflow"
    indicator: "liq_cascade_active"
    operator: "=="
    value: true
    description: "Cascada de liquidaciones activa → salir"
```

**La primera condición que se cumpla cierra la posición.** No hay prioridad entre ellas —
se evalúan en orden y la primera que dispara cierra todo.

---

## 9. Diseño Práctico de una Estrategia

### 9.1 Proceso de diseño

```
PASO 1: Hipótesis de mercado
  → ¿Qué condición de mercado quiero capturar?
  → ¿Por qué esa condición debería producir un movimiento?

PASO 2: Prefiltro macro
  → ¿En qué market_mode tiene sentido esta estrategia?
  → Definir allowed_market_modes

PASO 3: Condiciones obligatorias (required_conditions)
  → ¿Qué indicadores deben cumplirse SIEMPRE para que la tesis sea válida?
  → Usar timeframes mayores (4H) para el sesgo macro
  → Usar indicadores de alta señal (delta acum, absorción, OI alignment)
  → 2-4 condiciones máximo

PASO 4: Condiciones opcionales (optional_conditions)
  → ¿Qué indicadores añaden confianza pero no son indispensables?
  → Usar timeframes cortos (5m, DOM live) para timing de ejecución
  → Definir min_required (típicamente 1-2 de 3-5)

PASO 5: Niveles de precio
  → SL: debajo de estructura (nearest_bid_wall) o % fijo conservador
  → TP1: 1.5-2× el riesgo (R:R mínimo)
  → TP2: 2.5-3× el riesgo (si quieres dejar correr)

PASO 6: Exit config
  → trailing type: "structure" para scalping
  → activation_rr: 1.0 (activar trailing cuando el trade está en 1R de ganancia)
  → tp1_close_pct: 50 (cerrar mitad en TP1)
  → context_invalidation: true (siempre)
  → max_hold_seconds: 1800 scalping, 7200 intradía

PASO 7: Position size
  → base_pct: tamaño base con mínima confluencia
  → per_extra_optional: incremento por confianza extra
  → max_pct: límite de exposición máxima

PASO 8: Validar con backtest
  → Correr en modo fast (exploración rápida)
  → Si WR > 45% y PF > 1.2 → pasar a modo precise
  → Iterar ajustando thresholds o min_required
```

### 9.2 Reglas de diseño

**Las required_conditions definen la tesis — no las confirmaciones:**
```
❌ MAL: required: delta_current_5m > 0   ← se cumple el 50% del tiempo
✅ BIEN: required: absorption_sell_cluster_4h == true   ← evento específico
```

**Usar timeframes correctamente:**
```
required_conditions    → indicadores 4H (sesgo macro, contexto)
optional_conditions    → indicadores 5m / DOM live (timing de ejecución)
```

**min_required no debe ser igual al total de opcionales:**
```
❌ min_required: 4 con 4 condiciones → es efectivamente required, muy restrictivo
✅ min_required: 2 con 4 condiciones → flexibilidad con filtro de calidad
```

---

## 10. Ejemplos de Estrategias Diseñadas

### 10.1 Momentum OrderFlow Long

**Hipótesis:** Mercado alcista con delta acumulado positivo en 4H, absorción vendedora
confirmando que los compradores son institucionales, y spike de delta en 5m como
trigger de ejecución con DOM favorable.

```yaml
name: "Momentum_OrderFlow_Long"
version: "2.0"
description: "Long cuando hay momentum alcista confirmado por Order Flow Level 2"
direction: "LONG"
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE

required_conditions:
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Delta acum 24 barras 4H positivo (sesgo macro comprador)"

  - module: "orderflow"
    indicator: "delta"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Delta 4H actual positivo (presión compradora presente)"

  - module: "orderflow"
    indicator: "absorption_sell_cluster"
    timeframe: "4h"
    operator: "=="
    value: true
    description: "Absorción vendedora ≥2 huellas en 4H (compradores absorben oferta)"

  - module: "depth"
    indicator: "dom_imbalance_pct"
    operator: ">"
    value: 40
    description: "DOM imbalance extremo alcista — más bids que asks >40%"

  - module: "orderflow"
    indicator: "delta_current"
    timeframe: "5m"
    operator: ">"
    value: 100
    description: "Delta spike comprador en 5m (>100 BTC) — trigger de ejecución"

optional_conditions:
  min_required: 1
  conditions:
    - module: "general"
      indicator: "price_above_vwap_session"
      operator: "=="
      value: true
      description: "Precio sobre VWAP (contexto fino positivo)"

    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
      description: "Comprador pasivo visible en el DOM (sat on bid)"

stop_loss:
  type: "below_indicator"
  module: "depth"
  indicator: "nearest_bid_wall"
  value: 0.1
  offset_pct: 0.1

take_profit:
  type: "rr_ratio"
  value: 2.0

take_profit_2:
  type: "rr_ratio"
  value: 3.0

position_size:
  sizing_mode: convergence
  base_pct: 5.0
  per_extra_optional: 2.0
  max_pct: 10.0

exit_config:
  trailing:
    enabled: true
    type: "structure"
    activation_rr: 1.0
    use_vpoc: true
    offset_pct: 0.05
  tp1_close_pct: 50
  context_invalidation: true
  max_hold_seconds: 1800
  exit_on_exhaustion: false

exit_conditions:
  - module: "orderflow"
    indicator: "delta"
    timeframe: "5m"
    operator: "<"
    value: 0
    description: "Delta 5m se vuelve negativo — momentum termina"

  - module: "orderflow"
    indicator: "liq_cascade_active"
    operator: "=="
    value: true
    description: "Cascada de liquidaciones activa — salir inmediatamente"

tags:
  - momentum
  - orderflow
  - level2
```

### 10.2 Absorption Fade Long

**Hipótesis:** Soporte institucional visible con absorción vendedora pasiva activa.
Los vendedores están siendo absorbidos por un comprador institucional sentado en el bid.
La entrada es "fade" — contra el flujo vendedor visible, en favor del comprador oculto.

```yaml
name: "Absorption_Fade_Long"
version: "2.0"
description: "Long por absorción vendedora pasiva en soporte"
direction: "LONG"
primary_timeframe: "5m"
cooldown_seconds: 600
max_daily_trades: 5

allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE
  - TRANSITION

required_conditions:
  - module: "orderflow"
    indicator: "absorption_sell_cluster"
    timeframe: "4h"
    operator: "=="
    value: true
    description: "Absorción vendedora ≥2 huellas 4H — comprador institucional activo"

  - module: "depth"
    indicator: "passive_absorption_active"
    operator: "=="
    value: true
    description: "Absorción pasiva activa en libro — vendedores siendo absorbidos ahora"

  - module: "orderflow"
    indicator: "oi_longs_entering"
    timeframe: "4h"
    operator: "=="
    value: true
    description: "OI sube + delta positivo 4H → longs institucionales entrando"

optional_conditions:
  min_required: 1
  conditions:
    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
      description: "Sat on bid visible — comprador institucional en el libro"

    - module: "general"
      indicator: "price_above_vwap_session"
      operator: "=="
      value: true
      description: "Precio sobre VWAP (soporte dinámico respetado)"

stop_loss:
  type: "fixed_pct"
  value: 0.5

take_profit:
  type: "rr_ratio"
  value: 2.5

take_profit_2:
  type: "rr_ratio"
  value: 4.0

position_size:
  sizing_mode: fixed_usd
  fixed_usd_amount: 100.0

exit_config:
  trailing:
    enabled: true
    type: "structure"
    activation_rr: 1.0
    use_vpoc: true
    offset_pct: 0.05
  tp1_close_pct: 50
  context_invalidation: true
  max_hold_seconds: 1800
  exit_on_exhaustion: false

exit_conditions:
  - module: "depth"
    indicator: "passive_absorption_active"
    operator: "=="
    value: false
    description: "La absorción pasiva terminó — la tesis se invalidó"

  - module: "orderflow"
    indicator: "liq_cascade_active"
    operator: "=="
    value: true
    description: "Cascada de liquidaciones — salir con lo que hay"

tags:
  - absorption
  - level2
  - fade

### 10.3 VWAP Breakout Long

**Hipótesis:** Cuando el precio rompe el VWAP de sesión con absorción vendedora confirmada
en 4H y delta spike en 5m, buscar entradas largas. El comprador institucional está
absorbiendo la oferta y el precio sobre VWAP confirma que los largos controlan.

```yaml
name: "vwap_breakout_long"
version: "1.0"
description: "Long cuando el precio rompe VWAP con absorción institucional"
direction: "LONG"
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE
  - TRANSITION

required_conditions:
  # Tesis core: absorción vendedora 4H indica comprador institucional activo
  - module: "orderflow"
    indicator: "absorption_sell_count"
    timeframe: "4h"
    operator: ">="
    value: 2
    description: "Absorción vendedora 4H (≥2 huellas)"

  # Tesis: delta acumulado positivo confirma presión compradora macro
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Delta acum 24 barras 4H positivo"

optional_conditions:
  min_required: 2
  conditions:
    # Precio sobre VWAP confirma sesgo alcista de corto plazo
    - module: "general"
      indicator: "price_above_vwap_session"
      operator: "=="
      value: true
      description: "Precio sobre VWAP de sesión"

    # Sat on bid confirma soporte institucional en el libro
    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
      description: "Sat on bid activo"

    # Delta spike 5m confirma momentum de ejecución
    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 50
      description: "Delta spike comprador 5m (>50 BTC)"

    # DOM imbalance confirma presión compradora en tiempo real
    - module: "depth"
      indicator: "dom_imbalance_pct"
      operator: ">"
      value: 25
      description: "DOM imbalance comprador (>25%)"

stop_loss:
  type: "fixed_pct"
  value: 1.0

take_profit:
  type: "rr_ratio"
  value: 2.0

take_profit_2:
  type: "rr_ratio"
  value: 3.5

position_size:
  sizing_mode: convergence
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5

exit_config:
  trailing:
    enabled: true
    type: "structure"
    activation_rr: 1.0
    use_vpoc: true
    offset_pct: 0.05
  tp1_close_pct: 50
  context_invalidation: true
  max_hold_seconds: 1800
  exit_on_exhaustion: false

tags:
  - vwap
  - breakout
  - momentum
```

**Escenarios de Position Size según convergencia:**

| Escenario | Required | Optional Cumplidas | Position Size |
|-----------|----------|-------------------|---------------|
| Mínimo válido | 2/2 ✅ | 2/4 (min_required exacto) | 1.0% |
| Bueno | 2/2 ✅ | 3/4 (1 extra) | 1.25% |
| Excelente | 2/2 ✅ | 4/4 (2 extras) | 1.5% |
| Sin optional suficiente | 2/2 ✅ | 1/4 (no pasa min_required) | 0% — no hay señal |

---

## 11. Checklist Pre-Backtest

Antes de correr cualquier backtest, verificar:

```
□ ¿El patrón tiene sentido lógico de mercado? (no es fitting de datos)
□ ¿Las required_conditions capturan la tesis macro y no solo el trigger?
□ ¿El allowed_market_modes es coherente con la dirección?
□ ¿Las condiciones no son contradictorias entre sí?
□ ¿Las required usan timeframes adecuados (4H para macro, 5m para trigger)?
□ ¿El min_required no es igual al total de opcionales? (dejaría de ser opcional)
□ ¿El SL es alcanzable pero no tan ajustado que lo toquen por ruido?
□ ¿El TP1 tiene al menos R:R de 1.5?
□ ¿context_invalidation: true está configurado? (siempre recomendado)
□ ¿max_hold_seconds está dentro del horizonte operativo (scalping ≤ 1800)?
□ ¿La position_size es conservadora para la primera iteración?
```

---

*Documento actualizado: 3 de abril 2026*
*Versión: RTB-Flow v1.0*
