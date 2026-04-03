# Guía de Indicadores para Estrategias — RTB-Flow v1.0

> **Reemplaza:** Diseño de Jerarquía P1/P2/P3 (sistema antiguo)
>
> Este documento es una guía de referencia para seleccionar indicadores en las estrategias YAML del Motor de Señales v1.0, que usa el sistema de convergencia directa (required + optional conditions).

---

## 1. Sistema de Convergencia — Resumen

El Motor de Señales v1.0 usa:
- **Required Conditions (AND):** TODAS deben cumplirse para generar señal
- **Optional Conditions (N de M):** Al menos `min_required` de las condiciones deben cumplirse
- **Convergence Score:** Suma de todas las condiciones cumplidas → usa para position sizing

**No hay pesos P1/P2/P3.** La jerarquía viene de required vs optional, no de niveles de peso.

---

## 2. Estructura YAML v2.0

```yaml
name: "mi_estrategia"
direction: "LONG"

allowed_market_modes:
  - TRENDING_BULLISH
  - RANGE

required_conditions:
  - module: "orderflow"
    indicator: "delta_accum_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
    description: "Delta acum positivo 4H"

  - module: "orderflow"
    indicator: "absorption_sell_cluster"
    timeframe: "4h"
    operator: "=="
    value: true
    description: "Absorción vendedora confirmada"

optional_conditions:
  min_required: 2
  conditions:
    - module: "general"
      indicator: "price_above_vwap_session"
      operator: "=="
      value: true
      description: "Precio sobre VWAP"

    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
      description: "Sat on bid activo"

    - module: "orderflow"
      indicator: "delta_current_5m"
      operator: ">"
      value: 50
      description: "Delta spike 5m"

position_size:
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
```

---

## 3. Catálogo de Indicadores por Módulo

### 3.1 Módulo Order Flow (`orderflow`)

| Indicador | Timeframes | Tipo | Descripción | Uso típico |
|-----------|------------|------|-------------|------------|
| `delta_accum_24bars` | 4h | numeric | Delta acumulado 24 barras 4H | Required para sesgo macro |
| `delta_ratio_24bars` | 4h | numeric | Delta / Volume ratio normalizado | Required para sesgo |
| `delta_current_{tf}` | 5m, 15m, 1h | numeric | Delta de barra actual | Optional para momentum |
| `delta_{tf}` | 5m, 15m, 1h, 4h | numeric | Delta última barra cerrada | Optional para confirmación |
| `absorption_sell_cluster` | 4h, 1h | bool | Cluster de absorción vendedora | Required para reversión long |
| `absorption_buy_cluster` | 4h, 1h | bool | Cluster de absorción compradora | Required para reversión short |
| `absorption_sell_count_{tf}` | 5m, 15m, 4h | int | Count de absorciones en TF | Required/Optional |
| `cvd_divergence_{tf}` | 5m, 15m, 4h | string | CVD divergente: BULLISH/BEARISH/None | Optional |
| `cvd_direction_{tf}` | 5m, 15m, 1h, 4h | string | Dirección CVD: BUYERS/SELLERS/NEUTRAL | Optional |
| `aggressive_burst_detected` | — | bool | Burst de trades agresivos detectado | Required para momentum |
| `aggressive_whale_dominance` | — | string | Dominancia: BUY/SELL/NEUTRAL | Optional |
| `aggressive_rolling_{tf}` | 5m, 15m | numeric | Volumen agresivo acumulado en ventana | Optional |
| `sweep_detected` | — | bool | Sweep de liquidez detectado | Required para sweep |
| `sweep_direction` | — | string | Dirección sweep: BUY/SELL/None | Required para dirección |
| `level_rejection_long` | — | bool | Rechazo alcista en nivel clave | Optional |
| `level_rejection_short` | — | bool | Rechazo bajista en nivel clave | Optional |
| `trapped_longs_active_{tf}` | 5m, 15m, 1h, 4h | bool | Traders longs atrapados | Optional |
| `trapped_shorts_active_{tf}` | 5m, 15m, 1h, 4h | bool | Traders shorts atrapados | Optional |
| `oi_alignment_{tf}` | 1h, 4h | string | OI alineado: BULLISH/BEARISH/NEUTRAL | Optional filtro |
| `oi_longs_entering_{tf}` | 1h, 4h | bool | Nuevos longs entrando | Optional |
| `oi_shorts_entering_{tf}` | 1h, 4h | bool | Nuevos shorts entrando | Optional |
| `imbalance_ratio_{tf}` | 5m, 15m | numeric | Ratio imbalance | Optional |

### 3.2 Módulo Depth (`depth`)

| Indicador | Tipo | Descripción | Uso típico |
|-----------|------|-------------|------------|
| `sat_on_bid` | bool | Comprador pasivo absorbiendo ventas | Optional confirmación |
| `sat_on_offer` | bool | Vendedor pasivo absorbiendo compras | Optional confirmación |
| `dom_imbalance_pct` | numeric | Imbalance bid/ask % (-100 a +100) | Optional momentum |
| `nearest_bid_wall` | float/null | Precio del wall bid más cercano | Optional soporte |
| `nearest_ask_wall` | float/null | Precio del wall ask más cercano | Optional resistencia |
| `stacking_direction_signal` | string | Señal stacking: BULLISH/BEARISH/NEUTRAL | Optional |
| `pulling_direction_signal` | string | Señal pulling: BULLISH/BEARISH/NEUTRAL | Optional |
| `exhaustion_above` | bool | Exhaustion arriba del precio | Optional |
| `exhaustion_below` | bool | Exhaustion abajo del precio | Optional |
| `passive_absorption_active` | bool | Absorción pasiva sostenida activa | Required para reversión |
| `spoofing_detected` | bool | Spoofing detectado (usar como filtro negativo) | Optional filtro |
| `liq_above_avg_{tf}` | bool | Liquidaciones above average | Optional |
| `liq_dominant_{tf}` | string | Dirección liquidaciones dominantes | Optional |

### 3.3 Módulo General (`general`)

| Indicador | Tipo | Descripción | Uso típico |
|-----------|------|-------------|------------|
| `price_above_vwap_session` | bool | Precio sobre VWAP de sesión | Optional confirmación |
| `vwap_distance_pct` | numeric | Distancia % del precio al VWAP | Optional |
| `volume_{tf}_unusual` | bool | Volume spike detectado (z>2 OR p99) | Optional |
| `volume_{tf}_increasing` | string | Tendencia volume: SURGE/RISING/NORMAL/DECLINING/DRY | Optional |
| `trades_{tf}_vol_divergence` | string | WHALE/RETAIL/NEUTRAL | Optional |
| `oi_change_{tf}_pct` | numeric | Cambio % OI | Optional |

---

## 4. Escala de Indicadores Comunes

| Indicador | Escala real | Nota |
|---|---|---|
| `dom_imbalance_pct` | `-100` a `+100` | Positivo = bid dominante. `>30` = STRONG_BID |
| `cvd_divergence_{tf}` | `"BULLISH"` / `"BEARISH"` / `None` | **String, no bool** |
| `stacking_direction_signal` | `"BULLISH"` / `"BEARISH"` / `"NEUTRAL"` | String |
| `pulling_direction_signal` | `"BULLISH"` / `"BEARISH"` / `"NEUTRAL"` | String |
| `aggressive_rolling_5m` | BTC acumulados en ventana 5m | Sin timeframe en el nombre |
| `exhaustion_signal` | `"ABOVE"` / `"BELOW"` / `"BOTH"` / `"NONE"` | String |
| `sweep_direction` | `"BUY"` / `"SELL"` / `None` | Solo válido si `sweep_detected == True` |

---

## 5. Patrones de Diseño de Estrategias

### 5.1 Estrategia de Momentum

**Thesis:** El precio explota con volumen y presión institucional.

```yaml
required_conditions:
  - module: "orderflow"
    indicator: "delta_ratio_24bars"
    timeframe: "4h"
    operator: ">"
    value: 0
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
      value: "BUY"
```

### 5.2 Estrategia de Reversión

**Thesis:** El precio revierte desde un nivel con absorción institucional.

```yaml
required_conditions:
  - module: "orderflow"
    indicator: "absorption_sell_cluster"
    timeframe: "4h"
    operator: "=="
    value: true
  - module: "depth"
    indicator: "passive_absorption_active"
    operator: "=="
    value: true

optional_conditions:
  min_required: 1
  conditions:
    - module: "depth"
      indicator: "sat_on_bid"
      operator: "=="
      value: true
    - module: "orderflow"
      indicator: "level_rejection_long"
      operator: "=="
      value: true
```

### 5.3 Estrategia de Sweep Continuation

**Thesis:** El sweep barre stops y el precio revierte con presión compradora.

```yaml
required_conditions:
  - module: "orderflow"
    indicator: "sweep_detected"
    operator: "=="
    value: true
  - module: "orderflow"
    indicator: "sweep_direction"
    operator: "=="
    value: "UP"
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
      indicator: "nearest_bid_wall"
      operator: "!="
      value: null
```

---

## 6. Position Sizing

El convergence score determina el tamaño de posición:

```yaml
position_size:
  base_pct: 1.0        # Tamaño base (cuando se cumple mínimo)
  per_extra_optional: 0.25  # Incremento por cada opcional extra
  max_pct: 2.5         # Tope máximo
```

**Ejemplo:** base=1.0%, min_required=2, 4 opcionales cumplidas
→ size = 1.0 + (4-2)*0.25 = 1.5%

---

## 7. Timeframes y Capas

El sistema原来的layer概念已简化。现在的做法是：

| Tipo | Timeframes sugeridos | Descripción |
|------|---------------------|-------------|
| Required conditions | 4h, 1h | Contexto macro (lento) |
| Optional conditions | 5m, 15m, realtime | Ejecución (rápido) |

**Nota:** No hay `layer` en el YAML nuevo. La distinción context/trigger se hace vía timeframe en el indicador.

---

*Documento generado: 2 de abril 2026*
*Versión: RTB-Flow v1.0*
*Reemplaza: TRIGGER_WEIGHTS_DESIGN.md (sistema P1/P2/P3)*
