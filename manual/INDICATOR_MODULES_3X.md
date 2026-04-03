# Módulos de Indicadores 3.0, 3.1 y 3.2

> **RTB-Flow v1.0 — Documentación Técnica Completa**
>
> Este documento describe en profundidad el funcionamiento de los tres módulos de indicadores que alimentan el Motor de Señales: General (3.0), Order Flow (3.1) y Profundidad (3.2).

---

## 1. Introducción

### 1.1 Arquitectura General

El sistema de indicadores de RTB-Flow está organizado en tres módulos independientes que se ejecutan en paralelo, consumiendo datos del mismo flujo de WebSocket y escribiendo resultados en un `IndicatorRegistry` compartido:

```
┌──────────────────────────────────────────────────────────────────┐
│                    IndicatorRegistry (Key-Value Store)            │
│  Se accede uniformemente via: registry.get("module", "indicator")  │
└──────────────────────────────────────────────────────────────────┘
         ▲                    ▲                    ▲
         │                    │                    │
  ┌──────┴──────┐    ┌──────┴──────┐    ┌──────┴──────┐
  │  General     │    │  OrderFlow  │    │   Depth      │
  │  Module 3.0 │    │  Module 3.1 │    │  Module 3.2  │
  └─────────────┘    └─────────────┘    └─────────────┘
```

Cada módulo tiene responsabilidades específicas:

| Módulo | Enfoque | Datos que consume |
|--------|---------|-------------------|
| **3.0 General** | Contexto de precio y volumen | Trades, Klines, REST API |
| **3.1 OrderFlow** | Análisis de flujo agresivo (who is hitting who) | Trades del aggTrade stream |
| **3.2 Depth** | Análisis del orderbook pasivo (walls, spoofing, etc.) | Depth snapshots cada 100ms |

### 1.2 Flujo de Datos en Tiempo Real

```
Binance WebSocket Streams:
  - btcusdt@aggTrade     → OrderFlowModule (process_trade)
  - btcusdt@depth@100ms → DepthModule (on_depth_snapshot)
  - btcusdt@markPrice@1s → GeneralModule (funding, OI)
  - btcusdt@forceOrder   → OrderFlowModule (liquidations)
```

Cada módulo recibe los datos, procesa internamente con sus sub-calculadores, y escribe los resultados en el `IndicatorRegistry`. El Motor de Señales solo consulta el registry; nunca accede directamente a los módulos.

### 1.3 IndicatorRegistry

El registry es un diccionario anidado:

```python
registry = {
    "general": {
        "vwap_session": 70500.50,
        "price_above_vwap_session": True,
        "oi_current": 12345.67,
        ...
    },
    "orderflow": {
        "delta_5m": 45.3,
        "cvd_5m": 1234.5,
        "absorption_sell_count_5m": 2,
        ...
    },
    "depth": {
        "nearest_bid_wall": {"price": 70400, "qty": 15.2},
        "spoofing_detected": False,
        ...
    }
}
```

---

## 2. Módulo 3.0 — Indicadores Generales (GeneralModule)

El **GeneralModule** provee indicadores de contexto de mercado multi-timeframe: VWAP, Volume Profile, estadísticas de barras, Open Interest, y más.

### 2.1 Sub-calculadores del Módulo 3.0

```
GeneralModule (3.0)
├── VWAPMultiPeriod (sesión intra-día)
├── MultiPeriodVWAPCalculator (semanal, mensual, semestral, anual)
├── VolumeProfileCalculator (VPOC, VAH, VAL)
├── VolumeAnalyzer (análisis avanzado de volumen: z-score, percentiles, régimen, tendencia)
├── TradeActivityAnalyzer (análisis de trades: régimen, divergencia vol/trades WHALE/RETAIL)
├── BarStatsCalculator (DEPRECADO — solo mantiene bar_stats_4h_history para MarketMode)
├── OITracker (Open Interest via REST)
├── NetPositionTracker (Top Trader Long/Short Ratio)
├── FundingTracker (Funding Rate)
└── PriceLevelTracker (niveles históricos)
```

### 2.2 VWAPMultiPeriod — VWAP de Sesión

#### Concepto

El **VWAP (Volume Weighted Average Price)** es el precio promedio ponderado por volumen de la sesión actual. Es el nivel de referencia más importante para day traders.

```
VWAP_sesión = Σ(precio × cantidad) / Σ(cantidad)
```

#### Cómo Funciona

El `VWAPMultiPeriod` recibe cada trade del stream `aggTrade` y actualiza el VWAP incrementalmente:

```
Trade 1: precio=70500, cantidad=1.5 BTC
Trade 2: precio=70510, cantidad=2.3 BTC
Trade 3: precio=70495, cantidad=0.8 BTC

Σ(precio × cantidad) = (70500 × 1.5) + (70510 × 2.3) + (70495 × 0.8)
                     = 105750 + 162173 + 56396
                     = 324,319

Σ(cantidad) = 1.5 + 2.3 + 0.8 = 4.6 BTC

VWAP = 324319 / 4.6 = 70,503.04
```

#### Reset Diario

El VWAP de sesión se reinicia automáticamente cada día a las 00:00 UTC. Esto significa que el VWAP de sesión siempre refleja el promedio ponderado del día actual.

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `vwap_session` | VWAP de la sesión actual (intra-día) |
| `price_above_vwap_session` | Booleano: precio > VWAP |
| `price_vs_vwap_{tf}_pct` | Desviación en porcentaje vs VWAP |
| `vwap_session_position` | Posición del precio vs VWAP: `"ABOVE"` o `"BELOW"` |
| `vwap_session_1sd_upper` | Nivel de precio: VWAP + 1 desviación estándar |
| `vwap_session_1sd_lower` | Nivel de precio: VWAP - 1 desviación estándar |
| `vwap_session_2sd_upper` | Nivel de precio: VWAP + 2 desviaciones estándar |
| `vwap_session_2sd_lower` | Nivel de precio: VWAP - 2 desviaciones estándar |
| `vwap_session_tap` | True si precio tocó VWAP sesión (cooldown 180s) |
| `vwap_session_1sd_upper_tap` | True si precio tocó VWAP +1σ |
| `vwap_session_1sd_lower_tap` | True si precio tocó VWAP -1σ |
| `vwap_session_2sd_upper_tap` | True si precio tocó VWAP +2σ |
| `vwap_session_2sd_lower_tap` | True si precio tocó VWAP -2σ |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC (sesión intra-día activa)

Trades acumulados del día:
  - 12,500 trades
  - Volumen total: 1,245 BTC
  - Σ(precio × cantidad): 87,678,950

VWAP_sesión = 87,678,950 / 1,245 = 70,423.82 USDT

Precio actual = 70,512.50 USDT

price_above_vwap_session = True (70,512.50 > 70,423.82)
price_vs_vwap_session_pct = +0.126%
vwap_session_position = "ABOVE"

Bandas de desviación estándar (SD ponderada por volumen):
  SD = sqrt(Σ(price² × qty) / Σ(qty) - VWAP²) = 245.30

vwap_session_1sd_upper = 70,423.82 + 245.30 = 70,669.12
vwap_session_1sd_lower = 70,423.82 - 245.30 = 70,178.52
vwap_session_2sd_upper = 70,423.82 + 490.60 = 70,914.42
vwap_session_2sd_lower = 70,423.82 - 490.60 = 69,933.22
```

**Interpretación:** El precio está cotizando **0.126% por encima** del VWAP de la sesión, indicando que los compradores tienen el control promedio del día. Las bandas SD funcionan como niveles de reversión a la media: precio sobre 1SD = "caro", probable retorno al VWAP. Precio sobre 2SD = zona extrema, alta probabilidad de reversión.

### 2.3 MultiPeriodVWAPCalculator — VWAPs de Largo Plazo

#### Concepto

A diferencia del VWAP de sesión (intra-día), los VWAPs de largo plazo se calculan desde **klines históricos**:

| Período | Datos usados | Actualización |
|---------|-------------|---------------|
| Semanal | 168 klines 1h (~7 días) | Cada trade |
| Mensual | 720 klines 1h (~30 días) | Cada trade |
| Semestral | 180 klines 1D (~6 meses) | Al cierre 1D |
| Anual | 365 klines 1D (~1 año) | Al cierre 1D |

#### Cálculo (desde klines)

```
Precio Típico = (High + Low + Close) / 3
VWAP_período = Σ(Precio Típico × Volumen) / Σ(Volumen)
```

#### Cálculo con Desviación Estándar

Para períodos basados en **klines** (semestral, anual):
```
Precio Típico = (High + Low + Close) / 3
VWAP = Σ(Precio Típico × Volumen) / Σ(Volumen)
Varianza = Σ(Precio Típico² × Volumen) / Σ(Volumen) - VWAP²
SD = sqrt(Varianza)  (si varianza > 0)
```

Para períodos basados en **trades** (semanal, mensual):
```
VWAP = Σ(precio × cantidad) / Σ(cantidad)
Varianza = Σ(precio² × cantidad) / Σ(cantidad) - VWAP²
SD = sqrt(Varianza)  (si varianza > 0)
```

Bandas: VWAP ± 1×SD, VWAP ± 2×SD

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `vwap_weekly` | VWAP de la última semana |
| `vwap_monthly` | VWAP del último mes |
| `vwap_semiannual` | VWAP últimos 6 meses |
| `vwap_annual` | VWAP último año |
| `vwap_{period}_dev` | Desviación % del precio actual vs VWAP |
| `vwap_{period}_position` | "ABOVE" o "BELOW" |
| `vwap_{period}_1sd_upper` | VWAP + 1 desviación estándar |
| `vwap_{period}_1sd_lower` | VWAP - 1 desviación estándar |
| `vwap_{period}_2sd_upper` | VWAP + 2 desviaciones estándar |
| `vwap_{period}_2sd_lower` | VWAP - 2 desviaciones estándar |
| `vwap_{period}_tap` | True si precio tocó VWAP del período (cooldown 300s) |
| `vwap_{period}_1sd_upper_tap` | True si precio tocó VWAP +1σ del período |
| `vwap_{period}_1sd_lower_tap` | True si precio tocó VWAP -1σ del período |
| `vwap_{period}_2sd_upper_tap` | True si precio tocó VWAP +2σ del período |
| `vwap_{period}_2sd_lower_tap` | True si precio tocó VWAP -2σ del período |

Where {period} = weekly, monthly, semiannual, annual

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC

VWAPs calculados:
  - vwap_weekly = 70,890.12 USDT
  - vwap_monthly = 71,234.56 USDT
  - vwap_semiannual = 68,456.78 USDT
  - vwap_annual = 62,345.90 USDT

Precio actual = 70,512.50 USDT

vwap_weekly_dev = ((70,512.50 - 70,890.12) / 70,890.12) × 100 = -0.53%
vwap_monthly_dev = ((70,512.50 - 71,234.56) / 71,234.56) × 100 = -1.01%
vwap_semiannual_dev = ((70,512.50 - 68,456.78) / 68,456.78) × 100 = +3.00%
vwap_annual_dev = ((70,512.50 - 62,345.90) / 62,345.90) × 100 = +13.10%

vwap_weekly_position = "BELOW"
vwap_monthly_position = "BELOW"
vwap_semiannual_position = "ABOVE"
vwap_annual_position = "ABOVE"

Bandas SD (semanal):
  1SD = ±150.25 USDT → upper: 71,040.37 / lower: 69,739.87
  2SD = ±300.50 USDT → upper: 71,190.62 / lower: 71,589.62

Bandas SD (mensual):
  1SD = ±245.30 USDT → upper: 71,479.86 / lower: 70,989.26
  2SD = ±490.60 USDT → upper: 72,725.16 / lower: 70,744.96
```

**Interpretación:** El precio está **por debajo** del VWAP semanal y mensual, pero **por encima** del VWAP semestral y anual. Esto sugiere que aunque la tendencia de largo plazo es alcista, el corto plazo (semanal y mensual) está en corrección. Las bandas SD de la semana muestran que el precio está dentro del rango de 1SD, indicando un mercado equilibrado en ese horizonte.

### 2.4 VolumeProfileCalculator — VPOC, VAH, VAL

#### Concepto

El **Volume Profile** divide el rango de precio en bins de $10 (TICK_SIZE, constante no configurable) y acumula el volumen operado en cada nivel:

```
                    ▲
                    │
        ████        │        ████
        ████        │        ████
        ████   ████ │ ████   ████   ████
───────────────────────────────────────────
        ████   █████████████   ████
        ████   █████████████   ████
        ████        │        ████
                    │ VPOC
                    ▼

VPOC = Nivel con mayor volumen total operado
VAH = Límite superior del Value Area (70% del volumen)
VAL = Límite inferior del Value Area (70% del volumen)
```

#### Value Area

El **Value Area** contiene el 70% del volumen total operado. El algoritmo expande desde el VPOC hacia arriba y abajo hasta acumular 70%. VAH es el límite superior del Value Area y VAL es el límite inferior. Por encima del VAH queda ~15% del volumen, por debajo del VAL queda ~15%.

#### Timeframes y Fuentes de Datos

| Timeframe | Fuente de datos | Descripción |
|-----------|-----------------|-------------|
| 4H | aggTrade (trades en vivo) | 4 horas |
| 1D | aggTrade (trades en vivo) | Diario |
| 1W | aggTrade (trades en vivo) | Semanal (inicia lunes 00:00 UTC) |
| 1M | 720 klines 1h (~30 días) | Mensual |
| 6M | 180 klines 1D (~6 meses) | Semestral |
| 1Y | 365 klines 1D (~1 año) | Anual |

#### Naked VPOC Tracker

Un **Naked VPOC** es un VPOC que el precio **no ha tocado** desde su formación. Es un nivel de referencia significativo porque indica dónde hubo máximo volumen y el precio se alejó sin volver.

| Timeframe | Tolerancia de "tocar" |
|-----------|----------------------|
| 4H | 0.03% del precio |
| 1D | 0.05% del precio |
| 1W | 0.10% del precio |
| 1M | 0.15% del precio |
| 6M | 0.20% del precio |
| 1Y | 0.25% del precio |

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `vpoc_{tf}` | VPOC del timeframe (nivel de precio con mayor volumen) |
| `vah_{tf}` | Límite superior del Value Area (70% vol) |
| `val_{tf}` | Límite inferior del Value Area (70% vol) |
| `vpoc_{tf}_position` | "ABOVE" o "BELOW" vs precio actual |
| `vah_{tf}_position` | "ABOVE" o "BELOW" vs precio actual |
| `val_{tf}_position` | "ABOVE" o "BELOW" vs precio actual |
| `vpoc_{tf}_tap` | True si precio tocó VPOC recientemente (cooldown) |
| `vah_{tf}_tap` | True si precio tocó VAH recientemente |
| `val_{tf}_tap` | True si precio tocó VAL recientemente |

Where {tf} = 4h, 1D, 1W, 1M, 6M, 1Y

**Cooldowns de taps:**

| Timeframe | Cooldown |
|-----------|----------|
| 4h | 60s |
| 1D | 180s |
| 1W | 300s |
| 1M | 300s |
| 6M | 600s |
| 1Y | 600s |

#### Naked VPOCs

| Indicador | Descripción |
|-----------|-------------|
| `naked_vpocs_daily` | Lista de VPOCs diarios/4h no tocados (máx 30) |
| `naked_vpocs_weekly` | Lista de VPOCs semanales no tocados (máx 12) |
| `naked_vpocs_monthly` | Lista de VPOCs mensuales no tocados (máx 6) |
| `naked_vpoc_daily_tap` | True si precio tocó un naked VPOC daily |
| `naked_vpoc_weekly_tap` | True si precio tocó un naked VPOC weekly |
| `naked_vpoc_monthly_tap` | True si precio tocó un naked VPOC monthly |
| `naked_vpoc_nearest` | Naked VPOC más cercano al precio actual |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Timeframe: 4H

Volume Profile de la última vela 4H:
  Precio    Volumen   Acumulado   % del Total
  ─────────────────────────────────────────────
  70,550   12.3 BTC   12.3         3.1%
  70,540   18.7 BTC   31.0         7.8%
  70,530   45.2 BTC   76.2        19.2%  ← VPOC
  70,520   32.1 BTC  108.3        27.3%
  70,510   28.9 BTC  137.2        34.6%
  70,500   89.4 BTC  226.6        57.1%
  70,490   67.8 BTC  294.4        74.2%
  70,480   52.3 BTC  346.7        87.4%
  70,470   38.9 BTC  385.6        97.2%
  70,460   11.2 BTC  396.8       100.0%

Total volumen: 396.8 BTC
70% de 396.8 = 277.76 BTC

Algoritmo del Value Area:
  1. Empezar desde VPOC (70,530) = 76.2 BTC acumulados
  2. Expandir hacia arriba: 70,540 (31.0) → 87.2 BTC
  3. Expandir hacia abajo: 70,520 (108.3) → 195.5 BTC
  4. Continuar expandiendo bid y ask hasta 277.76 BTC
  5. VAH = 70,500 USDT (límite superior del 70%)
  6. VAL = 70,470 USDT (límite inferior del 70%)

vpoc_4h = 70,530 USDT
vah_4h = 70,500 USDT
val_4h = 70,470 USDT

Precio actual = 70,510 USDT

vpoc_4h_position = "ABOVE" (70,510 > 70,530? No, está por debajo → "BELOW")
vah_4h_position = "ABOVE" (70,510 > 70,500 → "ABOVE")
val_4h_position = "ABOVE" (70,510 > 70,470 → "ABOVE")

Naked VPOCs activos:
  naked_vpocs_daily = [70430, 70580, 70650, ...] (máx 30)
  naked_vpocs_weekly = [70320, 70890, ...] (máx 12)
  
  naked_vpoc_nearest = 70430 USDT (distancia: -80 USDT del precio)
```

**Interpretación:** El precio cotiza **por encima** del VAH y VAL, indicando que los compradores han controlado el rango de la última vela 4H. El VPOC en $70,530 actúa como imán de precio. El naked VPOC más cercano en $70,430 (a -80 USDT) es un nivel de referencia semanal no tocado.

### 2.5 VolumeAnalyzer — Análisis Avanzado de Volumen

**Archivo:** `backend/indicators/general/volume_analyzer.py`

#### Concepto

El `VolumeAnalyzer` proporciona análisis estadístico avanzado del volumen por timeframe. Reemplaza la funcionalidad de volumen del antiguo BarStatsCalculator con lógicas más sofisticadas para detectar condiciones de volumen significativas.

Recibe el volumen total de cada barra cerrada desde el aggregator (vía `on_period_close` en GeneralModule), lo agrega a un buffer circular (`deque`) por TF, y recalcula todas las estadísticas. Al arrancar el backend, los buffers se pre-cargan con klines históricas de Binance REST API (`seed_from_klines`), así las estadísticas están disponibles inmediatamente.

#### Lookbacks por Timeframe

Cada TF tiene un horizonte de referencia diferente, adaptado al tipo de operativa:

| Timeframe | Lookback | Horizonte | MIN_ENTRIES | Klines seed | Justificación |
|-----------|----------|-----------|-------------|-------------|---------------|
| 5m | 864 barras | **3 días** | 432 (1.5d) | 900 | Scalping: 3 ciclos completos Asia/EU/US |
| 15m | 1440 barras | **15 días** | 672 (7d) | 1500 | Intradiario: captura patrones semanales |
| 1h | 360 barras | **15 días** | 168 (7d) | 400 | Intradiario: 2 semanas de contexto |
| 4h | 180 barras | **30 días** | 84 (14d) | 200 | Swing: 1 mes de referencia |
| 1D | 90 barras | **90 días** | 30 (30d) | 100 | Macro: 1 trimestre de referencia |

**MIN_ENTRIES**: cantidad mínima de barras en el historial para publicar indicadores estadísticos. Antes de alcanzar este umbral, z-score/percentil/régimen/etc. retornan `None`. Esto evita estadísticas poco confiables con pocas muestras.

**Klines seed**: cantidad de klines descargadas de Binance al arrancar. Se excluye la última (barra en formación). Después del seed, cada barra nueva en vivo se agrega al historial existente sin perder continuidad.

#### Indicadores que Produce (11 por TF = 55 totales)

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `volume_{tf}` | float | Volumen total de la última barra cerrada en BTC |
| `volume_{tf}_avg` | float | Promedio simple rolling de toda la ventana de lookback |
| `volume_{tf}_sma_short` | float | SMA(6) — promedio de las últimas 6 barras (tendencia de corto plazo) |
| `volume_{tf}_sma_long` | float | SMA(24) — promedio de las últimas 24 barras (tendencia de largo plazo) |
| `volume_{tf}_zscore` | float | Z-score: `(volumen_actual - promedio) / desviación_estándar`. Mide cuántas desviaciones estándar se aleja del promedio. Si stddev=0, retorna 0 |
| `volume_{tf}_percentile` | int | Percentil rank-based (0-100): qué porcentaje del historial tiene volumen menor al actual. Robusto contra outliers, usa interpolación lineal |
| `volume_{tf}_atr` | float | ATR de volumen: promedio de `abs(vol[i] - vol[i-1])` sobre últimos 14 cambios. Mide la volatilidad del volumen entre barras consecutivas |
| `volume_{tf}_unusual` | bool | `True` si z-score > 2.0 OR percentil ≥ 99. Detecta spikes puntuales que NO son ruido normal |
| `volume_{tf}_increasing` | str | Tendencia de volumen en N barras recientes (ver tabla abajo) |
| `volume_{tf}_regime` | str | Clasificación del régimen actual de volumen (ver tabla abajo) |
| `volume_{tf}_lookback` | str | Label legible del periodo de referencia para frontend ("3d", "15d", "30d", "90d") |

#### Lógica de Tendencia (increasing) — Ratio SMA(6) / SMA(24)

Compara el promedio de las últimas 6 barras vs las últimas 24 para detectar si el volumen está en rampa, estable, o secándose.

| Ratio SMA(6)/SMA(24) | Estado | Significado |
|----------------------|--------|-------------|
| > 1.3 | **SURGE** | Rampa fuerte: las últimas 6 barras tienen 30%+ más volumen que las 24. Rally/breakout en curso |
| > 1.1 | **RISING** | Incremento moderado sostenido. Algo se está gestando |
| > 0.9 | **NORMAL** | Volumen estable, sin tendencia clara |
| > 0.7 | **DECLINING** | Volumen bajando. Posible agotamiento del movimiento |
| ≤ 0.7 | **DRY** | Volumen secándose. En rango = posible acumulación → breakout inminente |

#### Lógica de Régimen (regime) — Basado en Percentil

Clasifica el volumen actual comparado con el historial completo.

| Percentil | Régimen | Significado |
|-----------|---------|-------------|
| ≥ 95 | **EXPLOSIVE** | Top 5%. Evento excepcional: breakout, liquidación en cascada, flash crash |
| ≥ 75 | **HIGH** | Cuartil superior. Actividad significativa |
| ≥ 25 | **NORMAL** | Rango medio. Condiciones habituales de mercado |
| ≥ 10 | **LOW** | Volumen bajo. Mercado sin interés |
| < 10 | **DEAD** | Mercado muerto. No operar |

#### Cómo Interpretar en Trading

1. **`unusual=true` + `regime=EXPLOSIVE`** → evento mayor en curso. Verificar delta/CVD para dirección. Si delta está alineado con precio → breakout real. Si delta diverge → posible trampa.
2. **`increasing=SURGE` + `regime=HIGH`** → volumen en rampa sostenida. El movimiento tiene fuerza → operar a favor de la tendencia.
3. **`increasing=DRY` + mercado en rango** → secamiento pre-breakout. Clásica señal de Order Flow: la volatilidad del volumen baja antes de un movimiento grande.
4. **`zscore > 3`** → evento extremo (3+ desviaciones). Revisar si hay noticias macro o liquidaciones en cascada.

#### Ejemplo Completo

```
Timestamp: 2026-03-29 14:35:00 UTC
volume_5m:       450.2 BTC     ← volumen de la última barra cerrada
volume_5m_avg:   198.7 BTC     ← promedio de las últimas 864 barras (3 días)
volume_5m_zscore:  +3.1σ       ← 3.1 desviaciones por encima del promedio
volume_5m_percentile: P97      ← mayor que el 97% del historial
volume_5m_atr:    45.3 BTC     ← el volumen cambia ~45 BTC entre barras consecutivas
volume_5m_unusual: true        ← spike confirmado (z>2 + P97)
volume_5m_increasing: SURGE    ← las últimas 6 barras tienen 30%+ más vol que las 24
volume_5m_regime: EXPLOSIVE    ← top 5% del historial
volume_5m_lookback: 3d         ← estadísticas calculadas contra 3 días de referencia
```

**Interpretación:** Volumen de 450 BTC en una barra de 5m — 3.1σ sobre el promedio y en el percentil 97. La tendencia es SURGE (rampa sostenida) y el régimen es EXPLOSIVE. Esto indica un evento significativo: posible breakout, liquidación en cascada, o entrada institucional masiva. Verificar delta y CVD para determinar si es compra o venta.

### 2.5b TradeActivityAnalyzer — Análisis de Actividad de Trades

**Archivo:** `backend/indicators/general/trade_activity.py`

#### Concepto

El `TradeActivityAnalyzer` analiza el número de trades por barra con lógicas estadísticas análogas a VolumeAnalyzer. Usa los mismos lookbacks y horizontes para consistencia. Su indicador más valioso es la **divergencia volumen-trades** que diferencia actividad institucional (WHALE) de ruido retail (RETAIL).

La divergencia requiere que el coordinador (GeneralModule) pase el `volume_percentile` desde VolumeAnalyzer. El encadenamiento en `on_period_close` es: `bar_stats → volume_analyzer → trade_activity` (en ese orden).

#### Indicadores que Produce (9 por TF = 45 totales)

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `trades_{tf}` | int | Número de trades de la última barra cerrada |
| `trades_{tf}_avg` | float | Promedio rolling de la ventana de lookback |
| `trades_{tf}_zscore` | float | Z-score del trade count vs promedio. `None` si stddev=0 |
| `trades_{tf}_percentile` | int | Rank-based percentil (0-100): % del historial con menos trades |
| `trades_{tf}_unusual` | bool | `True` si z > 2 OR trade_count ≥ valor P99 del historial |
| `trades_{tf}_increasing` | str | Tendencia: SURGE / RISING / NORMAL / DECLINING / DRY (ratio SMA(6)/SMA(24) con thresholds: >2.0, >1.2, <0.8, <0.5) |
| `trades_{tf}_regime` | str | FRENZY (≥P95) / ACTIVE (≥P75) / NORMAL (≥P25) / QUIET (≥P10) / DEAD (<P10) |
| `trades_{tf}_vol_divergence` | str | Divergencia volumen-trades: WHALE / RETAIL / NEUTRAL |
| `trades_{tf}_lookback` | str | Label del periodo de referencia ("3d", "15d", "30d", "90d") |

#### Divergencia Volumen-Trades (indicador clave para trading)

Compara el percentil del trade count con el percentil del volumen (pasado desde VolumeAnalyzer) para detectar quién está moviendo el mercado.

| Condición | Señal | Qué pasa | Acción recomendada |
|-----------|-------|----------|-------------------|
| Vol percentil ≥ 75 AND Trades percentil < 50 | **WHALE** | Pocas órdenes pero de gran tamaño. Institucionales/whales entrando con bloques grandes | **Señal confiable.** Seguir la dirección del delta. Los whales suelen estar del lado correcto |
| Trades percentil ≥ 75 AND Vol percentil < 50 | **RETAIL** | Miles de órdenes pequeñas pero poco volumen total. Retail entrando en pánico (FOMO/capitulación) | **Señal NO confiable.** Frecuentemente marca el top/bottom de un movimiento de corto plazo. NO seguir ciegamente |
| Otro | NEUTRAL | Correlación normal entre volumen y número de trades | Sin divergencia significativa. Usar otros indicadores |

#### Cómo Interpretar en Trading

1. **`regime=FRENZY` + `vol_divergence=RETAIL`** → **máxima alerta de trampa**. Miles de retail entrando sin respaldo de volumen institucional. Probable reversa.
2. **`regime=ACTIVE` + `vol_divergence=WHALE`** → **señal de alta calidad**. Actividad elevada respaldada por órdenes institucionales. Operar a favor.
3. **`regime=QUIET` + `increasing=DRY`** → mercado dormido. Solo operar en extremos de rango con confirmación de otros indicadores (absorción, DOM, etc.).
4. **`unusual=true` sin `WHALE`** → spike de trades sin respaldo institucional. Probablemente noticias macro que mueven retail pero no smart money.

#### Ejemplo Completo — Escenario WHALE

```
trades_5m:       2,100          ← trades en la barra de 5m
trades_5m_avg:   4,500          ← promedio de 3 días
trades_5m_regime: QUIET         ← pocos trades (percentil bajo)
trades_5m_vol_divergence: WHALE ← pero el volumen está alto (institucional)

volume_5m:       380 BTC        ← volumen alto
volume_5m_percentile: P82       ← cuartil superior
volume_5m_regime: HIGH          ← volumen significativo
```

**Interpretación:** Solo 2,100 trades (QUIET) pero 380 BTC de volumen (HIGH, P82). Divergencia = WHALE → pocas órdenes pero de tamaño grande. Un institucional está posicionándose silenciosamente. Verificar delta para dirección y entrar a favor.

#### Ejemplo Completo — Escenario RETAIL

```
trades_5m:       12,500         ← trades altísimos
trades_5m_regime: FRENZY        ← actividad extrema
trades_5m_vol_divergence: RETAIL ← pero volumen bajo

volume_5m:       95 BTC         ← volumen bajo
volume_5m_percentile: P22       ← cuartil inferior
volume_5m_regime: NORMAL        ← nada especial en volumen
```

**Interpretación:** 12,500 trades (FRENZY) pero solo 95 BTC de volumen (P22). Divergencia = RETAIL → miles de órdenes de 0.007-0.01 BTC. Retail entrando en pánico/FOMO. Este movimiento probablemente NO tiene piernas — esperar reversa o al menos no seguir.

### 2.5c Seed Histórico al Arrancar

**Método:** `GeneralModule._seed_volume_trade_analyzers()` en `module.py`

Al inicializar el backend (o reiniciar), se descargan klines históricas de Binance REST API para cada TF y se alimentan los buffers de ambos analyzers via `seed_from_klines()`. Esto garantiza que las estadísticas estén disponibles desde el primer momento sin esperar horas/días.

**Flujo:**
1. Para cada TF, se llama `rest_client.get_klines(interval, limit)` con el límite de la tabla de lookbacks
2. Se parsean los campos: índice 5 = volume (BTC), índice 8 = number of trades
3. Se excluye la última kline (barra en formación, datos incompletos)
4. Se llama `volume_analyzer.seed_from_klines(tf, vol_klines)` → retorna indicadores
5. Se llama `trade_activity.seed_from_klines(tf, trade_klines, volume_percentile)` → retorna indicadores
6. Todos los indicadores se registran en el IndicatorRegistry via `self._set(name, value)`
7. A partir de ahí, cada barra nueva en vivo se agrega al historial existente sin perder continuidad

**Klines Binance format:** `[timestamp, open, high, low, close, volume, close_time, quote_vol, num_trades, taker_buy_base_vol, taker_buy_quote_vol, ignore]`

### 2.5d BarStatsCalculator — DEPRECADO

El `BarStatsCalculator` se mantiene activo **solo** para proveer `bar_stats_4h_history` que usa `MarketModeClassifier` para detectar HH/HL y LH/LL. Sus indicadores de volumen/delta están 100% duplicados con OrderFlow (Módulo 3.1) y Volume Analysis.

**Estado:** Será removido completamente cuando MarketModeClassifier migre a usar OHLCV + Volume Analysis directamente. No crear nuevas dependencias sobre `bar_stats_*`.

### 2.6 OITracker — Open Interest

#### Concepto

El **Open Interest (OI)** es el total de posiciones abiertas en el contrato perpetuo. Un aumento de OI confirma que hay dinero nuevo entrando al mercado; una disminución indica que posiciones se están cerrando.

El OI es un dato **global** del contrato perpetuo — no depende del timeframe de las velas. Es el total de posiciones abiertas en ese instante.

#### Polling

El OITracker pollsea la REST API de Binance cada **60 segundos**:

```
OI REST endpoint: https://fapi.binance.com/fapi/v1/openInterest
Polling interval: 60 segundos (no cambiar — OISignals lo necesita)
```

#### Historia Triple

El tracker mantiene tres historias para diferentes granularidades y horizontes:

| Historia | Muestreo | maxlen | Ventana temporal | Uso |
|----------|----------|--------|------------------|-----|
| `_history_short` | Cada 60s | 30 | 30 min de granularidad fina | Tendencia 1h (regresión lineal), flush detection, OISignals |
| `_history_long` | Cada 30min | 48 | 24h de contexto | Tendencia 4h, cambios % (1h/4h/24h), rango 24h |
| `_history_week` | Cada 30min (alimentado desde history_long) | 336 | 7 días (48 × 7) | Percentil semanal |

Las tres historias son ventanas deslizantes en memoria (deque con maxlen). Cuando llega una muestra nueva y el deque está lleno, se descarta la más antigua automáticamente.

#### Seed Histórico al Arrancar

Al inicializar el backend, el OITracker descarga OI histórico desde la REST API de Binance para pre-cargar sus historias:

| Historia | Endpoint | Parámetros | Resultado |
|----------|----------|------------|-----------|
| `_history_long` (24h) | `/futures/data/openInterestHist` | `period=30m, limit=336` | Últimas 48 muestras de 30min |
| `_history_week` (7d) | (mismo request) | — | Hasta 336 muestras de 30min (7 días) |
| `_history_short` (30min) | `/futures/data/openInterestHist` | `period=5m, limit=6` | 6 muestras de 5min |

Esto permite que al arrancar (o reiniciar) el backend, los indicadores de OI estén disponibles inmediatamente sin esperar horas:
- **high/low 24h**: disponible al instante (data de 24h precargada)
- **Cambio 1h/4h/24h %**: disponible al instante
- **Tendencia 4h**: disponible al instante (48 muestras precargadas)
- **Percentil 24h**: disponible al instante
- **Percentil 7D**: disponible al instante (336 muestras precargadas)

**Nota**: `_history_short` se seedea con granularidad 5min (la mínima de Binance openInterestHist), no 1min como el polling live. Las 6 muestras iniciales se complementan rápidamente con el polling cada 60s.

#### Indicadores que Produce (13 indicadores)

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `oi_current` | float | OI actual en BTC |
| `oi_trend_1h` | str | Tendencia OI 1h via regresión lineal: "rising"/"falling"/"flat" |
| `oi_trend_4h` | str | Tendencia OI 4h via regresión lineal: "rising"/"falling"/"flat" |
| `oi_change_1h_pct` | float/None | Cambio % en última hora (None si datos insuficientes) |
| `oi_change_4h_pct` | float/None | Cambio % en últimas 4 horas |
| `oi_change_day_pct` | float/None | Cambio % en últimas 24 horas |
| `oi_high_24h` | float | Máximo OI en 24h |
| `oi_low_24h` | float | Mínimo OI en 24h |
| `oi_percentile_24h` | float | Percentil actual dentro del rango 24h (0-100) |
| `oi_percentile_week` | float/None | Percentil actual dentro del rango 7 días (0-100, None si < 10 muestras) |
| `oi_divergence` | dict | Análisis de divergencia OI vs Precio (ver sección específica) |
| `oi_flush` | dict | Detección de liquidaciones masivas (ver sección específica) |
| `timestamp` | int | Timestamp del último poll en ms |

**Indicadores eliminados (versión anterior):** `oi_change` (absoluto), `oi_change_pct` (tick-to-tick), `oi_trend` (3 lecturas, demasiado corto para ser útil).

#### Algoritmo de Tendencia — Regresión Lineal

Las tendencias `oi_trend_1h` y `oi_trend_4h` usan **regresión lineal** del slope normalizado como % del promedio:

```python
slope_pct = (slope / mean_value) × 100
- slope_pct > +0.05% → "rising"
- slope_pct < -0.05% → "falling"
- else → "flat"
```

| Tendencia | Datos usados | Mínimo requerido |
|-----------|-------------|------------------|
| `oi_trend_1h` | Últimas 60 entradas de `_history_short` (1 por minuto) | 10 muestras |
| `oi_trend_4h` | Todas las entradas de `_history_long` (hasta 48 × 30min) | 4 muestras (~2h) |

Este enfoque es más robusto que comparar solo primera vs última muestra porque captura la **tendencia general** sin ser engañado por picos puntuales.

#### Divergencia OI vs Precio (`oi_divergence`)

Detecta cuando OI y precio se mueven en direcciones divergentes, lo cual es una señal poderosa para scalping/intraday:

```python
oi_divergence = {
    "type":             str,  # Tipo de divergencia
    "signal":           str,  # Interpretación de trading
    "oi_change_pct":    float,  # Cambio % OI 1h usado
    "price_change_pct": float,  # Cambio % precio 1h usado
}
```

**Umbrales:** OI ≥ ±0.3%, Precio ≥ ±0.15% (para filtrar ruido).

| Tipo | Condición | Señal | Significado para Trading |
|------|-----------|-------|--------------------------|
| `OI_UP_PRICE_DOWN` | OI sube > 0.3%, Precio baja > 0.15% | `SHORT_SQUEEZE_RISK` | Shorts entrando agresivamente contra el precio → potencial short squeeze inminente |
| `OI_UP_PRICE_UP` | OI sube, Precio sube | `TREND_CONFIRM` | Dinero nuevo entrando a favor → tendencia alcista confirmada |
| `OI_DOWN_PRICE_UP` | OI baja, Precio sube | `SHORT_COVERING` | Shorts cerrando posiciones → movimiento NO sostenible, posible reversa |
| `OI_DOWN_PRICE_DOWN` | OI baja, Precio baja | `CAPITULATION` | Longs cerrando en pérdida → posible fondo si hay volumen alto |
| `NEUTRAL` | No se cruzan umbrales | `NEUTRAL` | Sin señal clara de divergencia |

**Datos usados:** `oi_change_1h_pct` para OI, precio actual vs precio de hace ~1h del `_price_history_short`.

#### Detección de Flush / Wipeout (`oi_flush`)

Detecta caídas abruptas de OI que indican liquidaciones masivas (long squeeze o short squeeze):

```python
oi_flush = {
    "detected":         bool,    # True si se detectó flush
    "magnitude_pct":    float,   # % de caída del OI
    "direction":        str/None,  # "LONG_LIQUIDATION" / "SHORT_LIQUIDATION"
    "window_minutes":   int,     # Minutos que tomó la caída
}
```

**Lógica de detección:**
1. Escanea `_history_short` buscando el OI máximo en los últimos 15 minutos
2. Si la caída actual desde ese máximo es > **1.5%** y ocurrió en ≤ **5 minutos** → flush detectado
3. La dirección se infiere del precio: si precio bajó → `LONG_LIQUIDATION`, si subió → `SHORT_LIQUIDATION`

**Interpretación:**
- **LONG_LIQUIDATION**: Caída abrupta de OI + caída de precio = traders apalancados en long fueron liquidados. Posible fondo si el volumen de liquidaciones se agota.
- **SHORT_LIQUIDATION**: Caída abrupta de OI + subida de precio = traders en short fueron barridos. Posible techo si el volumen de cobertura se agota.

#### Ejemplo Completo

```
Timestamp: 2026-03-29 14:35:00 UTC

OI actual:          12.890,12 BTC
Rango 24h:          11.200,00 — 13.450,00 BTC
Percentil 24h:      75,2%
Percentil 7D:       62,8%

Cambios:
  1h:  +1,82%  (OI hace 1h: 12.660,00 BTC)
  4h:  +3,15%  (OI hace 4h: 12.496,00 BTC)
  24h: +4,41%  (OI hace 24h: 12.345,67 BTC)

Tendencias (regresión lineal):
  1h: rising  (slope_pct = +0,12%)
  4h: rising  (slope_pct = +0,08%)

Divergencia (ventana 1h):
  OI: +1,82%  Precio: -0,45%
  Tipo: OI_UP_PRICE_DOWN
  Señal: SHORT_SQUEEZE_RISK
  → Shorts entrando agresivamente, OI crece pero precio cae.
    Riesgo de short squeeze si el precio rebota.

Flush: No detectado (OI estable en últimos 15 min)
```

#### API Endpoint

```
GET /api/indicators/general/open-interest
```

Retorna todos los indicadores OI en formato JSON.

### 2.7 NetPositionTracker — Top Trader Long/Short Ratio

#### Concepto

El **Top Trader Position Ratio** de Binance indica la proporción de dinero real que los top traders (whales/institucionales) tienen posicionado en longs vs shorts.
Se ignora el "Account Ratio" porque contar cuentas es engañoso para scalping (1 whale cuenta igual que 1 retail). El "Position Ratio" pondera por volumen de la posición.

#### Polling y Seed Histórico

El tracker pollsea cada **5 minutos** y realiza un seed al arrancar:

```
Endpoint: https://fapi.binance.com/futures/data/topLongShortPositionRatio
Polling: cada 5 minutos
```

Al arrancar, descarga historial desde la REST API para poblar sus memorias sin depender de SQLite:
- `_history_short` (5m): Descarga 100 muestras (8 horas) para el cálculo inmediato de tendencias.
- `_history_week` (1h): Descarga 168 muestras (7 días) para el cálculo del percentil semanal.

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `net_ls_ratio` | Ratio L/S de posiciones Top Traders (ej: 1.25 = más longs) |
| `net_long_pct` | % de dinero en Long |
| `net_short_pct` | % de dinero en Short |
| `net_trend_1h` | Tendencia del ratio en 1H (regresión lineal: rising/falling/flat) |
| `net_trend_4h` | Tendencia del ratio en 4H (regresión lineal) |
| `net_percentile_7d` | Percentil del ratio en los últimos 7 días (>90% = Extremo Long) |
| `net_divergence` | Dict con divergencia Precio vs Net Position (4H) |

#### Divergencia Precio vs Net Position (`net_divergence`)

Mide el comportamiento de los Top Traders frente al movimiento del precio en las últimas 4 horas:

| Tipo | Condición (4H) | Señal | Interpretación |
|------|----------------|-------|----------------|
| `BULLISH_DIVERGENCE` | Precio cae > 0.5%, Ratio sube > 0.05 | `WHALES_BUYING_DIP` | Whales absorbiendo ventas retail, posible suelo. |
| `BEARISH_DIVERGENCE` | Precio sube > 0.5%, Ratio cae > 0.05 | `WHALES_SELLING_PUMP` | Whales distribuyendo en el pump, posible techo. |
| `BULLISH_CONFIRMATION` | Precio sube, Ratio sube | `TREND_CONFIRM` | Tendencia avalada por dinero inteligente. |
| `BEARISH_CONFIRMATION` | Precio cae, Ratio cae | `TREND_CONFIRM` | Tendencia bajista avalada por dinero inteligente. |

### 2.8 FundingTracker — Funding Rate

#### Concepto

El **Funding Rate** es el pago periódico entre holders de posiciones largas y cortas. Un funding rate positivo significa que los holders de longs pagan a los holders de shorts; negativo es al revés.

#### Fuente de Datos

El tracker consume `markPrice@1s` del WebSocket stream:

```
Funding rate se muestra en el ticker de Binance:
Funding: 0.0001% (cada 8 horas)
Next Funding: 2026-03-26 16:00:00 UTC
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `funding_rate_current` | Funding rate actual (% por cada 8h) |
| `funding_rate_indicative` | Funding rate indicatif del próximo settle |

---

### 2.9 PriceLevelTracker — Máximos y Mínimos por Período

#### Concepto

El **PriceLevelTracker** mantiene registros de máximo (`high`) y mínimo (`low`) del precio para cada período temporal, junto con el **rango** (diferencia entre high y low) y la **posición actual del precio dentro de ese rango**.

La idea es simple pero poderosa: saber dónde está el precio respecto a los extremos del período actual te da contexto inmediato sobre si estamos cerca de resistencia (`price_position` alto) o soporte (`price_position` bajo).

#### Períodos

El tracker cubre **6 períodos temporales**:

| Período | Inicio | Reseteo | Uso principal |
|---------|--------|---------|---------------|
| `daily` | 00:00 UTC | Cada día a medianoche | Scalping, intradía |
| `weekly` | Lunes 00:00 UTC | Cada lunes | Swing corto (2-5 días) |
| `monthly` | Día 1, 00:00 UTC | Cada primero de mes | Swing medio (1-4 semanas) |
| `quarterly` | 1-Ene / 1-Abr / 1-Jul / 1-Oct | Cada 3 meses | Swing largo |
| `semiannual` | 1-Ene / 1-Jul | Cada 6 meses | Posiciones de medio plazo |
| `annual` | 1-Ene | Cada 1 año | Contexto macro |

#### Cómo Funciona

**1. Detección de cambio de período**

Cada vez que llega un nuevo precio (`update(price, ts_ms)`), el tracker calcula el inicio del período actual:

```python
# Ejemplo: hoy es miércoles 2026-03-25 14:30:00 UTC
_current_period_start("daily", now)   → 2026-03-25 00:00:00 UTC
_current_period_start("weekly", now)   → 2026-03-23 00:00:00 UTC (lunes)
_current_period_start("monthly", now)  → 2026-03-01 00:00:00 UTC
_current_period_start("quarterly", now) → 2026-01-01 00:00:00 UTC
```

Si el `expected_start` es distinto al `_period_start` almacenado, significa que cambió el período → se reinician `high` y `low` a `price`.

**2. Actualización de extremos**

```python
# Si el precio supera el high actual, actualizar
if price > self._high[period]:
    self._high[period] = price

# Si el precio cae bajo el low actual, actualizar
if price < self._low[period]:
    self._low[period] = price
```

**3. Cálculo del rango y posición**

```python
range = high - low

# Posición del precio en el rango (solo daily/weekly/monthly)
# 0% = en el mínimo del período
# 100% = en el máximo del período
position_pct = (price - low) / range * 100
```

#### Inicialización desde Klines

Al arrancar el backend, `initialize_from_klines()` carga datos históricos para inicializar `high` y `low` de cada período correctamente, evitando el cold-start de "valores vacíos".

```python
# Desde klines diarios descargados
klines = api.get_klines(symbol="BTCUSDT", interval="1d", limit=100)

# El máximo de todos los klines es el high del período
high = max(k["high"] for k in klines)

# El mínimo de todos los klines es el low del período
low = min(k["low"] for k in klines)
```

#### Indicadores que Produce

El tracker produce **24 indicadores**:

| Indicador | Descripción | Períodos |
|-----------|-------------|----------|
| `price_high_{period}` | Máximo del período | daily, weekly, monthly, quarterly, semiannual, annual |
| `price_low_{period}` | Mínimo del período | daily, weekly, monthly, quarterly, semiannual, annual |
| `price_range_{period}` | Rango del período (high − low) | daily, weekly, monthly, quarterly, semiannual, annual |
| `price_position_{period}_pct` | Posición del precio en el rango (0-100%) | **solo** daily, weekly, monthly |

**Nota:** `price_position_{period}_pct` se publica solo para los 3 períodos más relevantes para trading (`daily`, `weekly`, `monthly`). Los períodos más largos (`quarterly`, `semiannual`, `annual`) se omiten porque su rango se reconstruye en pocas horas tras un reinicio del backend, dando valores imprecisos inicialmente.

#### Ejemplo Concreto

```
Fecha: 2026-03-25 14:30:00 UTC
Precio actual: $66,850

Supongamos que en lo que va del día (daily):
  High: $67,200
  Low:  $65,400
  Range: $1,800

  price_position_daily_pct = (66850 - 65400) / 1800 * 100
                           = 1450 / 1800 * 100
                           = 80.5%

Interpretación: El precio está en el percentil 80.5 del rango diario.
Estamos cerca del máximo del día → zona de resistencia.
```

```
Semana actual (weekly):
  High: $68,500
  Low:  $62,100
  Range: $6,400

  price_position_weekly_pct = (66850 - 62100) / 6400 * 100
                             = 4750 / 6400 * 100
                             = 74.2%

Interpretación: Precio en el percentil 74 del rango semanal.
Aún hay recorrido alcista hasta el máximo semanal ($68,500).
```

#### Interpretación para Trading

| Posición | Señal | Contexto |
|----------|-------|----------|
| `price_position` > 90% | **Extremo alto** | Posible rechazo, tomar profits de longs |
| `price_position` > 80% | **Zona de resistencia** | Búsqueda de shorts con confirmación |
| `price_position` 40-60% | **Centro del rango** | Sin sesgo direccional claro |
| `price_position` < 20% | **Zona de soporte** | Búsqueda de longs con confirmación |
| `price_position` < 10% | **Extremo bajo** | Posible rebote, cubrir shorts |

#### Uso en el Signal Engine

`price_position_daily_pct` es un indicador de **contexto** directo. Puede usarse como condición optional para evitar entradas en zonas extremas del rango:

```yaml
# Ejemplo: solo buscar longs si el precio no está en zona extrema alta
optional_conditions:
  min_required: 1
  conditions:
    - module: "general"
      indicator: "price_position_daily_pct"
      operator: "<"
      value: 85
      description: "Precio no está en zona extrema alta (<85%)"
```

Combinaciones comunes:
- `price_position_daily_pct` < 20% + `price_position_weekly_pct` < 30% → **sesgo bullish** (precio en zona de valor)
- `price_position_daily_pct` > 80% + `price_position_weekly_pct` > 70% → **sesgo bearish** (precio en zona de distribución)

---

## 2.10 PriceLevelTracker — Sistema de Breakout Detection

> **Extensión mayor del PriceLevelTracker原来的 sistema de niveles históricos.**
> Añade detección de **tap**, **breakout confirmado** y **false breakout** usando un state machine de 3 estados.

### Conceptos Fundamentales

#### Previous Period Levels

Cuando un período se resetea (nuevo día, nueva semana, etc.), el high/low actual se mueve a `_prev_high[period]` y `_prev_low[period]`:

```
Período anterior (ej: ayer):
  _prev_high["daily"] = $67.200  (máximo del día anterior)
  _prev_low["daily"]  = $65.400  (mínimo del día anterior)

Período actual (ej: hoy, en curso):
  _high["daily"] = $66.850  (high actual del día en curso)
  _low["daily"]  = $65.800  (low actual del día en curso)
```

Estos niveles previos son la **referencia para breakout**: si el precio rompe `$67.200` hacia arriba, es un breakout del máximo diario anterior.

#### Tap Detection

Un **tap** ocurre cuando el precio toca el nivel del período anterior:

| Parámetro | Valor |
|-----------|-------|
| Tolerancia | 0.05% del nivel (a $85.000 ≈ $42.50) |
| Cooldown | 300 segundos (5 minutos) |
| Tipo | Booleano — True cuando está dentro de ventana de cooldown |

```
Precio actual: $67.200
_prev_high["daily"] = $67.200

→ El precio acaba de tocar el máximo diario anterior
→ price_high_daily_tap = True (por 300s)

Después de 5 minutos:
→ price_high_daily_tap = False (cooldown expiró)
```

#### Breakout Detection — State Machine

El breakout usa un **state machine de 3 estados**:

```
        ┌─────────────────────────────────────────┐
        │                                         │
        ▼                                         │
    ┌───────┐    precio cruza    ┌──────────┐    │
────│  NONE │────────────────────▶│ PENDING  │───▶│ CONFIRMED
    └───────┘    el nivel         └──────────┘    │ (breakout)
        ▲                               │         │
        │                               │ close   │
        │          ┌───────────────────┘         │
        │          │ close rechaza                │
        │          ▼                             │
        │   ┌──────────────────┐                 │
        └──│ FALSE_BREAKOUT_P  │─────────────────┘
            └──────────────────┘
                (false breakout)
```

**Transiciones:**

| Estado actual | Evento | Nuevo estado |
|---------------|--------|--------------|
| NONE | precio cruza > prev_high | PENDING (high) |
| NONE | precio cruza < prev_low | PENDING (low) |
| PENDING | close > reference_level | CONFIRMED (breakout confirmado) |
| PENDING | close < reference_level | FALSE_BREAKOUT_PENDING |
| FALSE_BREAKOUT_PENDING | siguiente close | NONE (false breakoutemitido) |

**Mapa de Timeframe de Confirmación:**

| Período | Timeframe de confirmación | Razón |
|---------|---------------------------|-------|
| `daily` | 5m | Scalping: confirmación rápida |
| `weekly` | 5m | Swing corto: misma lógica |
| `monthly` | 15m | Swing medio: más paciencia |
| `quarterly` | 1h | Swing largo: timeframe mayor |
| `semiannual` | 1h | Posiciones de medio plazo |
| `annual` | 1h | Contexto macro |

#### False Breakout Detection

Un **false breakout** (o "wick rechazado") ocurre cuando:

1. El precio cruza el nivel (entra en PENDING)
2. El cierre de la barra **rechaza** el nivel (close del lado contrario)
3. La siguiente barra también cierra del mismo lado que rechaza

```
Ejemplo: False breakout en HIGH (wick arriba rechazado)

.prev_high = $67.200

Barra N:   High: $67.350 (wick sobre el nivel)
           Close: $67.180 (cierra DEBAJO del nivel)
           → Estado: FALSE_BREAKOUT_PENDING

Barra N+1: Close: $67.150 (otra vez debajo)
           → price_high_daily_breakout_false = True
           → Estado: NONE
```

### Indicadores que Produce — Tabla Completa (48 nuevos)

El tracker ahora produce **72 indicadores en total** (24 existentes + 48 nuevos):

#### Indicadores Originales (24)

| Indicador | Descripción | Períodos |
|-----------|-------------|----------|
| `price_high_{period}` | Máximo del período actual | 6 |
| `price_low_{period}` | Mínimo del período actual | 6 |
| `price_range_{period}` | Rango del período (high − low) | 6 |
| `price_position_{period}_pct` | Posición del precio en el rango (0-100%) | 3 |

#### Nuevos: Previous Period Levels (12)

| Indicador | Tipo | Descripción | Períodos |
|-----------|------|-------------|----------|
| `price_prev_high_{period}` | float | Máximo del período ANTERIOR | 6 |
| `price_prev_low_{period}` | float | Mínimo del período ANTERIOR | 6 |

#### Nuevos: Tap Detection (12)

| Indicador | Tipo | Descripción | Períodos |
|-----------|------|-------------|----------|
| `price_high_{period}_tap` | bool | Precio tocó prev_high (cooldown 300s) | 6 |
| `price_low_{period}_tap` | bool | Precio tocó prev_low (cooldown 300s) | 6 |

#### Nuevos: Breakout Detection (12)

| Indicador | Tipo | Descripción | Períodos |
|-----------|------|-------------|----------|
| `price_high_{period}_breakout` | bool | Breakout confirmado sobre prev_high | 6 |
| `price_low_{period}_breakout` | bool | Breakout confirmado bajo prev_low | 6 |

#### Nuevos: False Breakout Detection (12)

| Indicador | Tipo | Descripción | Períodos |
|-----------|------|-------------|----------|
| `price_high_{period}_breakout_false` | bool | Wick rechazado sobre prev_high | 6 |
| `price_low_{period}_breakout_false` | bool | Wick rechazado bajo prev_low | 6 |

### Interpretación para Trading

#### Tap — Señales de Nivel Tocado

| Indicador | Qué significa | Acción |
|-----------|---------------|--------|
| `price_high_{period}_tap = True` | El precio está tocando el máximo anterior | Zona de resistencia - precaución con longs |
| `price_low_{period}_tap = True` | El precio está tocando el mínimo anterior | Zona de soporte - precaución con shorts |
| Tap activo + price_position > 80% | Tocar máximo en zona extrema | possible rechazo inminente |
| Tap activo + price_position < 20% | Tocar mínimo en zona extrema | Posible rebote inminente |

#### Breakout Confirmado — Entradas

| Indicador | Qué significa | Acción |
|-----------|---------------|--------|
| `price_high_{period}_breakout = True` | Precio cerró sobre máximo anterior | Buscar LONG con confirmación |
| `price_low_{period}_breakout = True` | Precio cerró bajo mínimo anterior | Buscar SHORT con confirmación |

**Regla de confirmación:** El breakout SOLO se confirma cuando la barra del timeframe correspondiente cierra del lado correcto. No basta con el wick.

#### False Breakout — Señales de Contra-trend

| Indicador | Qué significa | Acción |
|-----------|---------------|--------|
| `price_high_{period}_breakout_false = True` | Wick arriba rechazado | Posible SHORT con SL en prev_high |
| `price_low_{period}_breakout_false = True` | Wick abajo rechazado | Posible LONG con SL en prev_low |

**Lógica:** Si el precio no puede mantener el breakout, los que entraron en breakout son atrapados. El precio típicamente vuelve al rango.

### Ejemplo Completo de Señal

```
Fecha: 2026-03-26 09:15:00 UTC
Precio actual: $67.250

Estado del tracker:
  _prev_high["daily"] = $67.200  (máximo ayer)
  _prev_low["daily"]  = $65.400  (mínimo ayer)

Indicadores actuales:
  price_prev_high_daily = 67.200
  price_prev_low_daily  = 65.400
  price_high_daily_tap  = True    (precio tocando máximo anterior)
  price_low_daily_tap   = False
  price_high_daily_breakout = False
  price_low_daily_breakout  = False
  price_high_daily_breakout_false = False
  price_low_daily_breakout_false  = False

  price_position_daily_pct = 95.2  (muy cerca del máximo del día)

Interpretación:
  → El precio está en el percentil 95 del rango diario (extremo alto)
  → Está tocando el máximo del día anterior ($67.200)
  → Hay TAP activo en el high (cooldown de 5 min)
  → NO hay breakout confirmado todavía

Sesgo: bearish en el corto plazo si no rompe con fuerza
```

### Ejemplo: Secuencia de Breakout

```
.precio = $67.200 (prev_high_daily)

09:00 - Barra 5m: High: $67.250, Close: $67.220
         → price cruza > 67.200 → estado: PENDING

09:05 - Barra 5m: Close: $67.240
         → Close > 67.200 (referencia) → CONFIRMED!
         → price_high_daily_breakout = True

09:10 - Barra 5m: Close: $67.280
         → Trend confirmado, seguirlong
```

### Ejemplo: Secuencia de False Breakout

```
.prev_high_daily = $67.200

09:00 - Barra 5m: High: $67.350, Close: $67.180
         → Wick sobre $67.200, pero close debajo
         → Estado: FALSE_BREAKOUT_PENDING

09:05 - Barra 5m: Close: $67.160
         → Otra vez debajo → FALSE BREAKOUT CONFIRMADO
         → price_high_daily_breakout_false = True
         → Estado: NONE

         → Los longs que entraron en 09:00 fueron atrapados
         → SL en $67.200 habría sido golpeado
```

### Uso en Estrategias YAML

#### Estrategia: Breakout Long con Filtros

```yaml
name: breakout_long_daily
direction: "LONG"

required_conditions:
  # Confirmación de breakout de máximo diario anterior
  - module: "general"
    indicator: "price_high_daily_breakout"
    operator: "=="
    value: true
    description: "Breakout confirmado del máximo diario"
  # No es false breakout
  - module: "general"
    indicator: "price_high_daily_breakout_false"
    operator: "=="
    value: false
    description: "No es false breakout"

optional_conditions:
  min_required: 1
  conditions:
    # Confirmación 5m: delta comprador
    - module: "orderflow"
      indicator: "delta_dominance"
      timeframe: "5m"
      operator: "=="
      value: "BUYERS"
      description: "Delta dominado por compradores en 5m"
```

#### Estrategia: Fade False Breakout

```yaml
name: fade_false_breakout_weekly
direction: "SHORT"

required_conditions:
  # False breakout del máximo semanal
  - module: "general"
    indicator: "price_high_weekly_breakout_false"
    operator: "=="
    value: true
    description: "False breakout del máximo semanal"
  # Posición del precio en zona extrema
  - module: "general"
    indicator: "price_position_weekly_pct"
    operator: ">"
    value: 75
    description: "Precio en zona extrema alta (>75%)"

optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "delta_dominance"
      timeframe: "5m"
      operator: "=="
      value: "SELLERS"
      description: "Delta dominado por vendedores en 5m"
```

#### Estrategia: Tap en Soporte con Rebote

```yaml
name: tap_rebound_weekly
direction: "LONG"

required_conditions:
  # Precio tocando mínimo semanal (soporte)
  - module: "general"
    indicator: "price_low_weekly_tap"
    operator: "=="
    value: true
    description: "Precio tocando mínimo semanal (tap)"
  # Precio en zona baja del rango semanal
  - module: "general"
    indicator: "price_position_weekly_pct"
    operator: "<"
    value: 25
    description: "Precio en zona baja del rango semanal (<25%)"

optional_conditions:
  min_required: 1
  conditions:
    # OI subiendo (no capitulación)
    - module: "general"
      indicator: "oi_trend_4h"
      operator: "=="
      value: "rising"
      description: "OI en tendencia alcista (4h)"
```

### Integración con el Motor de Señales

**`module.py process_trade()`:**
- Llama `get_breakout_indicators()` después de `update()` para publicar indicadores de tap/breakout

**`module.py on_period_close()`:**
- Llama `price_levels.on_bar_close()` con OHLCV de la barra cerrada
- Este método evalúa los state machines de breakout contra el timeframe de confirmación

---

## 3. Módulo 3.1 — Order Flow (OrderFlowModule)

El **OrderFlowModule** analiza el flujo de órdenes agresivo, respondiendo la pregunta: **¿Quién está golpeando a quién?** Es el módulo más directamente relacionado con la detección de presión institucional.

```
OrderFlowModule (3.1)
├── DeltaCalculator (delta por TF)
├── CVDCalculator (Cumulative Volume Delta)
├── AbsorptionDetector (absorción institucional)
├── AggressiveOrderTracker (whale tracking)
├── LiquidationTracker (liquidaciones forzadas)
├── TrappedTraderDetector (traders atrapados)
├── SweepDetector (barridas de liquidity)
├── ImbalanceCalculator (imbalances en footprint)
├── FootprintCalculator (volume profile por barra)
├── OISignalDetector (señales OI)
└── LevelRejectionCalculator (rechazos en niveles)
```

### 3.1 DeltaCalculator — Delta por Timeframe

#### Concepto

El **Delta** es la diferencia entre volumen comprador y vendedor en cada trade:

```
Delta = buy_volume - sell_volume
```

Un trade tiene dos perspectivas:
- **Buyer asaker (is_buyer_maker = True)**: El aggressor es el vendedor. El precio baja. Delta negativo.
- **Buyer asaker (is_buyer_maker = False)**: El aggressor es el comprador. El precio sube. Delta positivo.

#### Cálculo Incremental

El `DeltaCalculator` recibe cada trade del stream `aggTrade` y actualiza el delta de cada timeframe:

```
Trade recibido: precio=70500, cantidad=2.5 BTC, is_buyer_maker=False
→ El comprador aggressó → delta_positivo += 2.5

Trade siguiente: precio=70510, cantidad=0.8 BTC, is_buyer_maker=True
→ El vendedor aggressó → delta_negativo += 0.8

delta_5m += (2.5 - 0.8) = +1.7 BTC
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `delta_{tf}` | Delta de la barra cerrada |
| `delta_current_{tf}` | Delta parcial de la barra en curso |
| `delta_buy_volume_{tf}` | Volumen comprador total |
| `delta_sell_volume_{tf}` | Volumen vendedor total |
| `delta_ratio_{tf}` | Ratio buy/sell (0-1, donde 0.5 = equilibrado) |
| `delta_dominance_{tf}` | "BUYERS"/"SELLERS"/"NEUTRAL" |
| `delta_accum_24bars_{tf}` | Suma de deltas de últimas 24 barras |
| `delta_ratio_24bars_{tf}` | Ratio delta acum / vol total 24 barras |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Timeframe: 5m
Precio actual: 70,520 USDT

Trades de la barra 5m actual (en formación):
  Trade 1: +2.5 BTC @ 70,510 (comprador aggressó)
  Trade 2: -0.8 BTC @ 70,515 (vendedor aggressó)
  Trade 3: +5.2 BTC @ 70,520 (comprador aggressó)
  Trade 4: -1.3 BTC @ 70,520 (vendedor aggressó)
  ... (total 847 trades)

Acumulado:
  buy_volume_5m = 345.2 BTC
  sell_volume_5m = 201.8 BTC
  delta_current_5m = 345.2 - 201.8 = +143.4 BTC

  delta_ratio_5m = 345.2 / (345.2 + 201.8) = 0.63
  (63% del volumen fue comprador)

  delta_dominance_5m = "BUYERS"

Barra anterior (cerrada):
  delta_5m (cerrada) = +67.3 BTC
  buy_volume_5m = 212.5 BTC
  sell_volume_5m = 145.2 BTC

Acumulado 24 barras 5m (120 min = 2h):
  delta_accum_24bars_5m = +1,234.5 BTC
  volume_total_24bars_5m = 3,456.7 BTC
  delta_ratio_24bars_5m = 1,234.5 / 3,456.7 = 0.357
```

**Interpretación:** El delta actual de +143.4 BTC con ratio 0.63 indica presión compradora fuerte en esta barra de 5 minutos. El ratio 24 barras de 0.357 muestra que en las últimas 2 horas los compradores han dominado ligeramente.

### 3.2 CVDCalculator — Cumulative Volume Delta

#### Concepto

El **CVD (Cumulative Volume Delta)** acumula el delta de cada trade continuamente, creando una línea que representa el flujo neto de volumen comprador vs vendedor:

```
CVD = Σ(delta_de_cada_trade) = Σ(buy_volume - sell_volume)
```

A diferencia del delta por barra (que se reinicia en cada vela), el CVD es continuo.

#### Detección de Divergencia

El CVD también detecta **divergencias** entre el flujo de volumen y el precio:

| Tipo | Condición | Señal |
|------|-----------|-------|
| **Divergencia Alcista** | Precio hace lower low pero CVD hace higher low | CVD diverge del precio al alza |
| **Divergencia Bajista** | Precio hace higher high pero CVD hace lower high | CVD diverge del precio a la baja |

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `cvd_{tf}` | Valor actual del CVD |
| `cvd_change_{tf}` | Cambio entre barras |
| `cvd_direction_{tf}` | "RISING"/"FALLING"/"FLAT" |
| `cvd_divergence_{tf}` | "BULLISH"/"BEARISH"/None |
| `cvd_divergence_{tf}_bars_ago` | Cuántas barras atrás ocurrió la divergencia |
| `cvd_divergence_{tf}_strength` | "STRONG" (≤2 barras) o "WEAK" |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Timeframe: 5m
Precio actual: 70,520 USDT

CVD acumulativo (últimas 10 barras 5m):
  Barra 1 (cerrada): CVD = +500.0
  Barra 2 (cerrada): CVD = +540.0
  Barra 3 (cerrada): CVD = +580.0
  Barra 4 (cerrada): CVD = +620.0
  Barra 5 (cerrada): CVD = +590.0  ← CVD cayó!
  Barra 6 (cerrada): CVD = +560.0  ← CVD sigue cayendo
  Barra 7 (cerrada): CVD = +530.0
  Barra 8 (cerrada): CVD = +510.0
  Barra 9 (cerrada): CVD = +490.0  ← CVD hace lower low
  Barra 10 (actual): CVD = +520.0

Precio (últimas 10 barras):
  Barra 1: low = 70,200
  Barra 2: low = 70,250
  Barra 3: low = 70,300
  Barra 4: low = 70,350
  Barra 5: low = 70,380  ← Precio hizo higher low
  Barra 6: low = 70,420
  Barra 7: low = 70,480
  Barra 8: low = 70,490
  Barra 9: low = 70,510  ← Precio hizo higher low
  Barra 10: low = 70,520 (actual)

Análisis de divergencia:
  → Precio barras 5-9: hizo higher lows (70,380 → 70,420 → 70,490 → 70,510)
  → CVD barras 5-9: hizo lower lows (590 → 560 → 530 → 490)

  → DIVERGENCIA BAJISTA detectada!
  → cvd_divergence_5m = "BEARISH"
  → cvd_divergence_5m_bars_ago = 4 (hace 4 barras)
  → cvd_divergence_5m_strength = "STRONG" (≤2 barras desde el inicio)
```

**Interpretación:** El CVD está divergiendo negativamente del precio. El precio está haciendo higher lows (más alto) pero el flujo de volumen está haciendo lower lows (menos volumen comprador). Esto advierte que la presión compradora está debilitándose aunque el precio suba — **señal bearish**.

### 3.3 AbsorptionDetector — Detección de Absorción

#### Concepto

La **absorción** ocurre cuando hay un flujo de volumen agresivo significativo pero el precio **no se mueve** en la dirección esperada. Esto indica que hay participantes grandes (generalmente institucionales) absorbiendo el volumen sin mover el precio:

```
Absorción Vendedora:
  - Delta muy negativo (mucha venta agresiva)
  - Pero el precio NO baja (los sellers están siendo absorbidos)

Absorción Compradora:
  - Delta muy positivo (mucha compra agresiva)
  - Pero el precio NO sube (los buyers están siendo absorbidos)
```

#### Cálculo

```
Absorción Venta = delta > threshold AND price_change_pct ≤ 0
Absorción Compra = delta < -threshold AND price_change_pct ≥ 0

threshold = max(avg_abs_delta × 1.5, total_vol × 0.10)
```

El threshold se calcula dinámicamente basado en:
1. El delta absoluto promedio del lookback × 1.5
2. O el 10% del volumen total

#### Cluster de Absorción

Un **cluster** es cuando hay ≥2 huellas de absorción en las últimas 5 barras. Un cluster es una señal más fuerte que una absorción individual.

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `absorption_buy_{tf}` | Booleano: absorción compradora activa |
| `absorption_sell_{tf}` | Booleano: absorción vendedora activa |
| `absorption_buy_cluster_{tf}` | Señal P1: cluster de absorciones compradoras |
| `absorption_sell_cluster_{tf}` | Señal P1: cluster de absorciones vendedoras |
| `absorption_buy_count_{tf}` | Conteo de absorciones comprador en TF |
| `absorption_sell_count_{tf}` | Conteo de absorciones vendedoras en TF |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Timeframe: 4H

Parámetros calculados:
  avg_abs_delta_4h = 45.0 BTC
  total_vol_4h = 890.0 BTC
  threshold = max(45.0 × 1.5, 890.0 × 0.10) = max(67.5, 89.0) = 89.0 BTC

Barra 4H actual (en curso):
  delta_4h = -156.3 BTC  ← Fuerte presión vendedora
  price_change_pct = +0.12%  ← Pero el precio SUBE!

  → -156.3 < -89.0 (threshold) AND +0.12% ≥ 0

  → ABSORCIÓN VENDEDORA detectada!
  → absorption_sell_4h = True

Barras anteriores (últimas 5):
  Barra 1: delta=-89.2, pct=-0.15% → absorción (threshold superado)
  Barra 2: delta=-12.3, pct=+0.02% → NO absorción (delta bajo threshold)
  Barra 3: delta=-95.1, pct=+0.08% → absorción
  Barra 4: delta=-67.2, pct=-0.03% → NO absorción (threshold no superado)

Conteo de absorciones en últimas 5 barras:
  absorption_sell_count_4h = 2

Cluster detection:
  → 2 absorciones卖家 en últimas 5 barras ≥ 2

  → absorption_sell_cluster_4h = True  ← SEÑAL P1!
```

**Interpretación:** Hubo un cluster de 2 absorciones vendedoras en 4 horas — alguien grande está vendiendo pero el precio no baja porque hay compradores institucionales absorbiendo todo ese volumen. Esto es una **señal P1 alcista** porque indica que los vendedores están siendo "comidos" por compradores más grandes.

### 3.4 ImbalanceCalculator — Imbalances en Footprint

#### Concepto

Un **imbalance** es cuando en un nivel de precio específico, hay significativamente más volumen comprador que vendedor (o viceversa):

```
Imbalance Ratio = buy_volume / sell_volume

Si ratio ≥ 3:1 → Imbalance significativo
```

#### Tipos de Imbalance

| Tipo | Descripción | Ejemplo |
|------|-------------|---------|
| **Simple** | Un nivel con ratio ≥ 3:1 | Nivel $70,500: 45 BTC buy, 8 BTC sell |
| **Stacked** | ≥3 imbalances consecutivos (niveles adyacentes) | $70,500, $70,490, $70,480 todos con buy > sell |
| **Diagonal** | Buy vol en nivel n vs sell vol en nivel n+1 | Buy @ $70,500, sell @ $70,510 |

#### Parámetros

```python
TICK_SIZE = $10              # Tamaño del bin de precio
IMBALANCE_RATIO = 3.0        # Mínimo 3:1 para considerar imbalance
MIN_VOL_THRESHOLD = 0.001 BTC # Volumen mínimo para contar
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `imbalance_buy_count_{tf}` | Conteo de imbalances compradores en TF |
| `imbalance_sell_count_{tf}` | Conteo de imbalances vendedores en TF |
| `imbalance_stacked_buy_{tf}` | Booleano: ≥3 imbalances consecutivos bid |
| `imbalance_stacked_sell_{tf}` | Booleano: ≥3 imbalances consecutivos ask |
| `imbalance_stacked_buy_zone_{tf}` | Zona de stacked buy (precio bajo → alto) |
| `imbalance_dominant_{tf}` | "BUY"/"SELL"/"NEUTRAL" |
| `imbalance_diagonal_{tf}` | Conteo de imbalances diagonales |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Timeframe: 5m

Footprint de la barra 5m actual:
  Nivel $70,530: buy_vol=45.2, sell_vol=12.3 → ratio=3.67 → IMBALANCE BUY
  Nivel $70,520: buy_vol=23.1, sell_vol=8.9 → ratio=2.60 → NO imbalance
  Nivel $70,510: buy_vol=67.8, sell_vol=15.4 → ratio=4.40 → IMBALANCE BUY
  Nivel $70,500: buy_vol=89.3, sell_vol=18.2 → ratio=4.91 → IMBALANCE BUY
  Nivel $70,490: buy_vol=34.5, sell_vol=12.1 → ratio=2.85 → NO imbalance
  Nivel $70,480: buy_vol=12.3, sell_vol=45.8 → ratio=0.27 → IMBALANCE SELL

Conteo:
  imbalance_buy_count_5m = 3  ($70,530, $70,510, $70,500)
  imbalance_sell_count_5m = 1  ($70,480)

Stacked detection:
  → $70,530, $70,510, $70,500 son consecutivos y todos IMBALANCE BUY
  → 3 niveles consecutivos ≥ threshold de stacked (≥3)

  → imbalance_stacked_buy_5m = True
  → imbalance_stacked_buy_zone_5m = {"low": 70470, "high": 70540}

  → 3 imbalances consecutivos en 30 puntos de rango = zona de acumulación compradora

imbalance_dominant_5m = "BUY"
imbalance_diagonal_5m = 0  (no diagonales detectados)
```

**Interpretación:** Hay un **stacked buy** en la zona $70,500-$70,530 con 3 niveles de imbalance comprador. Esto indica acumulación institucional agresiva en esa zona. El imbalance vendedor en $70,480 es aislado y no configura stacked.

### 3.5 AggressiveOrderTracker — Tracking de Ballenas

#### Concepto

El `AggressiveOrderTracker` rastrea órdenes grandes (≥0.01 BTC) y especialmente whales (≥0.1 BTC) que aggressan el libro. El tamaño de la orden indica el tipo de participante:

| Tipo | Tamaño | Participante probable |
|------|--------|----------------------|
| Large | ≥0.01 BTC | Trader avanzado / mini-whale |
| Whale | ≥0.1 BTC | Institucional / smart money |

#### Burst Detection

Un **burst** es cuando ≥5 órdenes de whale aparecen en la misma dirección en menos de 60 segundos:

```
burst_5m = True si (whale_buy_count_5m ≥ 5 OR whale_sell_count_5m ≥ 5) en <60s
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `aggressive_whale_buy_count_5m` | Conteo de whales compradoras en 5m |
| `aggressive_whale_buy_volume_5m` | Volumen total de whales compradoras |
| `aggressive_whale_sell_count_5m` | Conteo de whales vendedoras en 5m |
| `aggressive_whale_sell_volume_5m` | Volumen total de whales vendedoras |
| `aggressive_whale_ratio` | Ratio buy/sell volume de whales |
| `aggressive_whale_dominance` | "BUY"/"SELL"/"NEUTRAL" |
| `aggressive_burst_detected` | Booleano: burst en últimas señales |
| `aggressive_burst_direction` | "BUY"/"SELL" |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Ventana: 5m

Trades de whale detectados:
  14:31:05 - BUY 0.25 BTC @ 70,510
  14:31:12 - BUY 0.18 BTC @ 70,515
  14:31:23 - BUY 0.45 BTC @ 70,520  ← burst de compra?
  14:31:28 - BUY 0.32 BTC @ 70,525
  14:31:41 - BUY 0.15 BTC @ 70,530
  14:31:52 - SELL 0.22 BTC @ 70,530
  14:32:03 - BUY 0.28 BTC @ 70,535
  14:32:15 - BUY 0.19 BTC @ 70,540
  14:32:28 - BUY 0.41 BTC @ 70,545
  14:32:41 - BUY 0.33 BTC @ 70,550  ← 5 buys en 36 segundos = BURST

aggressive_whale_buy_count_5m = 9
aggressive_whale_buy_volume_5m = 2.56 BTC
aggressive_whale_sell_count_5m = 1
aggressive_whale_sell_volume_5m = 0.22 BTC

aggressive_whale_ratio = 2.56 / 0.22 = 11.64
aggressive_whale_dominance = "BUY"

aggressive_burst_detected = True
aggressive_burst_direction = "BUY"

Análisis:
  → 5 buys de whale en 36 segundos = BURST DE COMPRA
  → Ratio whales buy/sell = 11.64x
  → Dominancia abrumadoramente compradora
```

**Interpretación:** Hubo un **burst de compra institucional** con 9 trades de whale compradores vs 1 vendedor. El ratio de 11.64x indica presión compradora institucional masiva. El burst de 5 buys en 36 segundos es una señal de que smart money está aggressando al alza agresivamente.

### 3.6 SweepDetector — Barridas de Liquidity

#### Concepto

Un **sweep** es una движение rápido del precio que atraviesa múltiples niveles del orderbook, "barrriendo" las órdenespasivas que estaban ahí. Generalmente ocurre antes de reversiones o continuaciones fuertes.

#### Detección

```
Parámetros:
  SWEEP_WINDOW_MS = 100ms    # Ventana de tiempo
  SWEEP_MIN_LEVELS = 3       # Mínimo 3 niveles atravesados
  SWEEP_MIN_VOLUME = 0.05 BTC # Volumen mínimo

Sweep detectado si:
  1. Trades aggressivos en ventana de 100ms
  2. Precio avanza progresivamente en una dirección
  3. Se atraviesan ≥3 niveles
  4. Volumen acumulado ≥ 0.05 BTC
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `sweep_detected` | Booleano: sweep activo (<30s post-sweep) |
| `sweep_direction` | "BUY"/"SELL" |
| `sweep_volume` | Volumen del sweep |
| `sweep_price_range` | Rango de precio atravesado |
| `sweep_levels` | Cantidad de niveles atravesados |
| `sweep_count_5m` | Conteo de sweeps en últimos 5 min |
| `sweep_dominant_5m` | "BUY"/"SELL"/"BALANCED" |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC

Sweep detectado a las 14:34:58:

 trades en ventana 14:34:58.000 - 14:34:58.095 (95ms):
   14:34:58.012 - BUY  0.08 BTC @ 70,490
   14:34:58.023 - BUY  0.12 BTC @ 70,495
   14:34:58.041 - BUY  0.15 BTC @ 70,502
   14:34:58.058 - BUY  0.22 BTC @ 70,510
   14:34:58.071 - BUY  0.18 BTC @ 70,520
   14:34:58.089 - BUY  0.09 BTC @ 70,530

Precio movimiento: 70,490 → 70,530 = +$40
Niveles atravesados: 70,490, 70,495, 70,500, 70,502, 70,510, 70,520, 70,530 = 7 niveles
Volumen total: 0.84 BTC

sweep_detected = True
sweep_direction = "BUY"
sweep_volume = 0.84 BTC
sweep_price_range = 40 USDT
sweep_levels = 7
sweep_count_5m = 3

sweep_dominant_5m = "BUY" (3 sweeps buy vs 0 sell)
```

**Interpretación:** Hubo un **sweep de compra** que traversó 7 niveles ($40) en menos de 100ms con 0.84 BTC de volumen. Esto indica que el precio "barrío" las órdenes de venta pasivas en el camino hacia arriba. En análisis técnico clásico, esto se conoce como un "stop run" que frecuentemente resulta en un rechazo inmediato o continuación.

### 3.7 TrappedTraderDetector — Traders Atrapados

#### Concepto

Un trader queda **atrapado** cuando compra/vende en un nivel y el precio se mueve en su contra antes de que pueda cerrar. Los trapped traders son importantes porque eventualmente tendrán que cerrar sus posiciones (comprando/vendiendo), lo que crea presión de mercado:

```
Largo atrapado: Entró en long @ $70,500, precio ahora @ $70,380 ($-120 de su entry)
→ Tendrá que vender para detener pérdida
→ Creará presión vendedora adicional

Corto atrapado: Entró en short @ $70,500, precio ahora @ $70,620 (+$120 de su entry)
→ Tendrá que comprar para detener pérdida
→ Creará presión compradora adicional
```

#### Detección

```
Parámetros:
  PRICE_BIN = $50           # Granularidad de niveles
  TRAP_THRESHOLD = $100       # Precio debe moverse >$100 contra posición
  MAX_BARS_AGE = 50 barras   # Considerar hasta 50 barras atrás

Lógica:
  - Para cada barra, calcular el "entry zones" de trades grandes
  - Si precio actual está >$100 por debajo del nivel → longs atrapados
  - Si precio actual está >$100 por arriba del nivel → shorts atrapados
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `trapped_longs_active_{tf}` | Booleano: hay longs atrapados |
| `trapped_longs_count_{tf}` | Cantidad de longs atrapados |
| `trapped_longs_volume_{tf}` | Volumen de longs atrapados |
| `trapped_longs_zones_{tf}` | Lista de zonas con longs atrapados |
| `trapped_shorts_active_{tf}` | Booleano: hay shorts atrapados |
| `trapped_shorts_count_{tf}` | Cantidad de shorts atrapados |
| `trapped_shorts_volume_{tf}` | Volumen de shorts atrapados |
| `trapped_shorts_zones_{tf}` | Lista de zonas con shorts atrapados |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Precio actual: 70,380 USDT
Timeframe: 5m

Zonas de trades昨天的 (últimas 50 barras 5m = ~4h):

Zona $70,520-$70,540 (hace 2 horas):
  - 45 trades de compra, avg price $70,530
  - Precio actual: $70,380
  - Diferencia: $70,380 - $70,530 = -$150

  → Shorts atrapados en $70,530! (precio subió $150 por encima)

Zona $70,350-$70,380 (hace 1 hora):
  - 67 trades de venta, avg price $70,365
  - Precio actual: $70,380
  - Diferencia: $70,380 - $70,365 = +$15

  → No hay traps (el precio está dentro del rango)

Zona $70,500-$70,520 (hace 30 min):
  - 34 trades de compra, avg price $70,510
  - Precio actual: $70,380
  - Diferencia: $70,380 - $70,510 = -$130

  → Longs atrapados en $70,510! (precio cayó $130 por debajo)

trapped_longs_active_5m = True
trapped_longs_count_5m = 1 zona
trapped_longs_volume_5m = 34 trades (estimado ~45 BTC)
trapped_longs_zones_5m = [{"zone": "70500-70520", "avg_price": 70510, "pct_loss": -0.18%}]

trapped_shorts_active_5m = True
trapped_shorts_count_5m = 1 zona
trapped_shorts_volume_5m = 45 trades (estimado ~60 BTC)
trapped_shorts_zones_5m = [{"zone": "70520-70540", "avg_price": 70530, "pct_profit": +0.21%}]
```

**Interpretación:** Hay **shorts atrapados** en $70,530 que actualmente están en +$150 de profit. Tarde o temprano necesitarán tomar profit (comprar), lo que crearásupport en ese nivel. También hay longs atrapados en $70,510 con -$130 de pérdida, que eventualmentecerrarán (vender), creando resistencia en ese nivel.

### 3.8 LiquidationTracker — Liquidaciones Forzadas

#### Concepto

Las **liquidaciones** ocurren cuando traders con apalancamiento ven sus posiciones cerradas automáticamente porque el precio se movió en su contra. Las liquidaciones grandes son visibles en el orderbook como "bloques de ejecución" y pueden causar cascades de volatilidad.

```
Liquidation LONG: Short traders son liquidados
→ Sus posiciones son compradas forzosamente
→ Crean presión compradora momentánea

Liquidation SHORT: Long traders son liquidados
→ Sus posiciones son vendidas forzosamente
→ Crean presión vendedora momentánea
```

#### Cascade Detection

Una **cascade** es cuando ≥10 liquidaciones del mismo lado ocurren en 60 segundos:

```
CASCADE_WINDOW = 60s
CASCADE_MIN_COUNT = 10 liquidaciones

cascade_detectada si: count_same_side >= 10 en ventana de 60s
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `liq_cascade_active` | Booleano: cascade activa (<60s) |
| `liq_cascade_direction` | "LONG_LIQUIDATION"/"SHORT_LIQUIDATION" |
| `liq_long_volume_{tf}` | Volumen liquidado long en TF |
| `liq_short_volume_{tf}` | Volumen liquidado short en TF |
| `liq_dominant_{tf}` | "LONGS"/"SHORTS"/"BALANCED" |
| `liq_above_avg_{tf}` | Booleano: vol > 1.5× promedio últimas 5 barras |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
forceOrder stream events:

  14:34:05 - LONG LIQUIDATED @ 70,480, qty=2.5 BTC, side=SELL
  14:34:08 - LONG LIQUIDATED @ 70,475, qty=1.8 BTC, side=SELL
  14:34:12 - LONG LIQUIDATED @ 70,468, qty=3.2 BTC, side=SELL
  14:34:15 - LONG LIQUIDATED @ 70,460, qty=0.9 BTC, side=SELL
  14:34:19 - LONG LIQUIDATED @ 70,455, qty=2.1 BTC, side=SELL
  14:34:22 - LONG LIQUIDATED @ 70,448, qty=1.5 BTC, side=SELL
  14:34:26 - LONG LIQUIDATED @ 70,440, qty=4.2 BTC, side=SELL
  14:34:29 - LONG LIQUIDATED @ 70,432, qty=2.8 BTC, side=SELL
  14:34:33 - LONG LIQUIDATED @ 70,425, qty=1.9 BTC, side=SELL
  14:34:37 - LONG LIQUIDATED @ 70,418, qty=3.5 BTC, side=SELL
  14:34:41 - LONG LIQUIDATED @ 70,410, qty=2.2 BTC, side=SELL  ← 11ma en 36s
  14:34:52 - LONG LIQUIDATED @ 70,402, qty=1.6 BTC, side=SELL

Liquidation cascade:
  - 12 liquidaciones LONG en 47 segundos
  - Volumen total: 30.2 BTC
  - Side: todas LONG

  → LIQ_CASCADE_ACTIVE = True
  → LIQ_CASCADE_DIRECTION = "LONG_LIQUIDATION"
  → Precio bajó de $70,480 a $70,402 (-$78 en 47s)

liq_short_volume_5m = 0
liq_long_volume_5m = 30.2 BTC
liq_dominant_5m = "LONGS"

liq_above_avg_5m = True (30.2 > 1.5 × avg_5m de 8.2 = 12.3)
```

**Interpretación:** Hubo una **cascade de liquidaciones de longs** con 12 liquidaciones en 47 segundos ($30.2 BTC de volumen). El precio cayó $78 en el proceso. Este tipo de cascade frecuentemente encuentra soporte cuando todas las liquidaciones largas han sido absorbidas.

### 3.9 LevelRejectionCalculator — Rechazos en Niveles Clave

#### Concepto

El `LevelRejectionCalculator` detecta cuando el precio **testa un nivel** (VPOC, VAH, VAL, VWAP, Naked VPOC) y **rechaza** desde ahí con volumen y delta coherente.

#### Fases de Detección

```
1. APERTURA: Precio entra dentro de 0.15% de un nivel
2. OBSERVACIÓN: Ventana de 45 segundos
3. CONFIRMACIÓN: 
   - Micro-delta acumulado revierte ≥30 BTC en dirección contraria, O
   - Hay absorción pasiva + delta coherente
```

#### Prioridad de Niveles

```
1. VPOC
2. VAH (Value Area High)
3. VAL (Value Area Low)
4. NAKED_VPOC
5. VWAP
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `level_rejection_long` | Booleano: rechazo alcista confirmado |
| `level_rejection_short` | Booleano: rechazo bajista confirmado |
| `level_rejection_level` | Precio del nivel rechazado |
| `level_rejection_type` | "VPOC"/"VAH"/"VAL"/"NAKED_VPOC"/"VWAP" |
| `level_rejection_watching` | Booleano: observando potencial rechazo |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC

Nivel de referencia:
  VPOC_5m = 70,530 USDT
  Tolerancia 0.15% = ±$10.60

Secuencia de events:

14:35:05 - Precio cruza 70,525 (dentro de tolerancia VPOC)
  → level_rejection_watching = True
  → Observando por 45 segundos

14:35:12 - Precio testa 70,532 (dentro de tolerancia)
  → Sigue observando

14:35:25 - Trades en zona:
  Trade 1: BUY 0.8 BTC @ 70,530
  Trade 2: SELL 1.2 BTC @ 70,531  ← delta negativo
  Trade 3: SELL 1.5 BTC @ 70,528  ← delta negativo
  Trade 4: SELL 0.9 BTC @ 70,527  ← delta negativo
  Trade 5: BUY 2.1 BTC @ 70,525  ← absorción compradora?

14:35:38 - Micro-delta acumulado desde apertura:
  BUY: 0.8 + 2.1 = 2.9 BTC
  SELL: 1.2 + 1.5 = 2.7 BTC
  Net: +0.2 BTC (no llega a 30 BTC threshold)

  Pero hay absorción compradora + delta coherente?
  → Absorption detector marca: absorption_buy_5m = True
  → Delta cohérente con dirección del rechazo?

14:35:45 - Precio rechaza desde 70,532 y cae a 70,500
  → Confirma rechazo! delta coherente + absorción indica intención

level_rejection_short = True
level_rejection_level = 70532 USDT
level_rejection_type = "VPOC"
level_rejection_watching = False
```

**Interpretación:** El precio testeó el VPOC en $70,532, hubo absorción compradora con delta coherente (los vendedores fueron absorbidos), y el precio rechazó a la baja. Es una señal de que el nivel VPOC actúacomo resistencia.

### 3.10 FootprintCalculator — Volume Profile por Barra

#### Concepto

El **Footprint** es el Volume Profile por barra, mostrando el desglose de buy/sell volume en cada nivel de precio:

```
                    ▲
                    │
        ████  ████ │        ████  ████
        B:12  B:23  │        S:45  S:34
        ████████████ │ ████████████████
        ████████████ │ ████████████████
        B:34  B:67  │        S:12  S:8
        ████████████ │ ████████████████
                    │
                    ▼

B = Buy volume en ese nivel
S = Sell volume en ese nivel
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `footprint_vpoc_{tf}` | VPOC del footprint |
| `footprint_vah_{tf}` | VAH del footprint |
| `footprint_val_{tf}` | VAL del footprint |
| `footprint_profile_{tf}` | Perfil completo buy/sell por nivel |
| `footprint_single_prints_{tf}` | Gaps (single prints) en el perfil |
| `footprint_high_vol_nodes_{tf}` | Niveles con >2× promedio de vol |
| `footprint_low_vol_nodes_{tf}` | Niveles con <0.5× promedio de vol |
| `naked_vpoc_count_{tf}` | Conteo de naked VPOCs en TF |
| `naked_vpoc_nearest_above_{tf}` | Naked VPOC más cercano arriba del precio |
| `naked_vpoc_nearest_below_{tf}` | Naked VPOC más cercano abajo del precio |

---

## 4. Módulo 3.2 — Profundidad (DepthModule)

El **DepthModule** analiza el orderbook pasivo, respondiendo: **¿Dónde está el dinero grande pasivo?** Es el módulo más directamente relacionado con la detección de paredes de liquidez, spoofing, y acumulación institucional.

```
DepthModule (3.2)
├── BookTracker (CORE - listener pattern para snapshots)
├── WallDetector (walls, thick walls)
├── SpoofingDetector (walls que desaparecen sin ejecución)
├── StackingDetector (acumulación de órdenes)
├── PullingDetector (retiro de órdenes)
├── LTHTClassifier (persistencia temporal de walls)
├── LayeringDetector (órdenes artificiales)
├── ExhaustionDetector (zonas de baixa liquidez)
├── PassiveAbsorptionDetector (absorción pasiva)
├── FlippingDetector (cambio rápido del lado dominante)
├── PayMovementDetector (movimentos rápidos)
└── WallPersistenceAnalyzer (análisis histórico de persistencia)
```

### 4.1 BookTracker — CORE del Módulo Depth

#### Concepto

El **BookTracker** es el corazón del DepthModule. Recibe snapshots del orderbook cada 100ms, los compara con el snapshot anterior, y clasifica los cambios:

#### Clasificaciones de Cambio

| Tipo | Descripción |
|------|------------|
| `NEW_LEVEL` | Nivel aparece (qty_before=0, qty_after>0) |
| `STACKING` | Cantidad aumenta en nivel existente (delta>0) |
| `PULLING` | Cantidad disminuye sin ejecución en ese tick |
| `EXECUTION` | Cantidad disminuye con trades ≥80% de la qty |
| `REMOVED_LEVEL` | Nivel desaparece (qty>0 → 0) sin ejecución |

#### Flujo de Procesamiento

```
Depth Snapshot recibido (100ms)
         │
         ▼
  Comparar con snapshot anterior
         │
         ├── Nuevo nivel? → NEW_LEVEL → Notificar listeners
         ├── Qty aumentó? → STACKING → Notificar listeners
         ├── Qty disminuyó + trade correlacionado? → EXECUTION
         ├── Qty disminuyó sin trade? → PULLING → Notificar listeners
         └── Nivel desapareció sin trade? → REMOVED_LEVEL → Notificar listeners
         │
         ▼
  Guardar snapshot como "anterior" para próximo ciclo
```

#### Indicadores que Produce

El BookTracker **no produce indicadores directamente** — es un **notifier** que informa a los demás componentes:

```python
book_tracker.register_listener(wall_detector.on_book_changes)
book_tracker.register_listener(spoofing_detector.on_book_changes)
book_tracker.register_listener(stacking_detector.on_book_changes)
book_tracker.register_listener(pulling_detector.on_book_changes)
```

### 4.2 WallDetector — Detección de Walls

#### Concepto

Un **wall** es un nivel del orderbook con cantidad significativamente mayor al promedio. Indica dónde está el "dinero grande" pasivo esperando ser executado.

#### Detección

```
Parámetros:
  WALL_THRESHOLD_ABS = 5.0 BTC   # Mínimo absoluto
  WALL_THRESHOLD_SIGMA = 2.0     # Múltiplo de desviación estándar
  WALL_REAPPEAR_WINDOW = 2.0s    # Un wall que reaparece pronto es más confiable

Wall detectado si:
  qty >= max(5 BTC, avg_qty + 2 × σ)
```

#### Thick Wall

Un **thick wall** es cuando hay ≥3 niveles consecutivos con qty > avg + 1.5σ. Es más significativo que un wall individual.

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `bid_walls` | Lista de walls bid: `{"price": 70400, "qty": 15.2, "first_seen": ts, ...}` |
| `ask_walls` | Lista de walls ask |
| `bid_wall_count` | Cantidad de walls bid activos |
| `ask_wall_count` | Cantidad de walls ask activos |
| `nearest_bid_wall` | Wall bid más cercano al precio |
| `nearest_ask_wall` | Wall ask más cercano al precio |
| `wall_dominant` | "BID"/"ASK"/"NEUTRAL" (lado con más wall) |
| `thick_wall_bid` | Booleano: hay thick wall bid |
| `thick_wall_ask` | Booleano: hay thick wall ask |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Precio actual: 70,520 USDT

Orderbook snapshot:
  Bids (precio → qty):
    70,450 → 2.3 BTC
    70,440 → 8.9 BTC  ← Wall? (avg=3.2, σ=1.8 → 3.2+2×1.8=6.8 < 8.9)
    70,430 → 3.1 BTC
    70,420 → 1.2 BTC
    70,410 → 15.7 BTC ← WALL! (>>6.8 threshold)
    70,400 → 4.5 BTC
    ...

  Asks (precio → qty):
    70,550 → 3.4 BTC
    70,560 → 12.8 BTC ← WALL! (>>7.2 threshold)
    70,570 → 2.1 BTC
    70,580 → 8.2 BTC  ← Wall? (avg=3.8, σ=2.1 → 3.8+2×2.1=8.0 < 8.2)
    70,590 → 1.5 BTC
    ...

Análisis de thick walls:
  Bid niveles consecutivos sobre threshold:
    $70,410: 15.7 BTC → sobre 6.8
    $70,400: 4.5 BTC → bajo threshold
    → No thick wall bid

  Ask niveles consecutivos sobre threshold:
    $70,560: 12.8 BTC → sobre 7.2
    $70,570: 2.1 BTC → bajo
    → No thick wall ask

bid_walls = [{"price": 70410, "qty": 15.7, "first_seen": 1619350400000}]
ask_walls = [{"price": 70560, "qty": 12.8, "first_seen": 1619350380000}]

nearest_bid_wall = {"price": 70410, "qty": 15.7, "distance_pct": -0.16%}
nearest_ask_wall = {"price": 70560, "qty": 12.8, "distance_pct": +0.057%}

wall_dominant = "NEUTRAL" (1 bid wall, 1 ask wall)

thick_wall_bid = False
thick_wall_ask = False
```

**Interpretación:** Hay un wall de compra en $70,410 (15.7 BTC) y un wall de venta en $70,560 (12.8 BTC). El wall de compra está más cerca del precio (-0.16%) y es ligeramente más grande, indicando que hay más soporte que resistencia cerca del precio actual. El mercado está relativamente equilibrado.

### 4.3 SpoofingDetector — Detección de Spoofing

#### Concepto

El **spoofing** ocurre cuando alguien coloca un wall grande con la intención de cancelarlo antes de que sea executado. El objetivo es:
1. Crear la ilusión de soporte/resistencia
2. Mover el precio en la dirección deseada
3. Cancelar las órdenes antes de que sean llenas

#### Detección

```
Parámetros:
  SPOOFING_QTY_MIN = 2.0 BTC     # Mínimo para considerar spoofing
  SPOOFING_MAX_DURATION = 600s    # 10 minutos max de vida
  SPOOFING_NEAR_DISTANCE = $200   # Debe estar <$200 del precio
  SPOOFING_DISAPPEAR_RATIO = 80% # Si qty cayó >80%

Lógica:
  1. Wall existía con qty >= 2 BTC
  2. Duró entre 10s y 10min
  3. Estaba <$200 del precio
  4. Desapareció (qty < 20% del original) sin ejecución
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `spoofing_detected` | Booleano: spoofing activo (<2 min) |
| `spoofing_last` | Último evento: `{price, side, qty, existed_seconds}` |
| `spoofing_count_5m` | Conteo en últimos 5 min |
| `spoofing_bid_count_5m` | Conteo de spoofing en bids |
| `spoofing_ask_count_5m` | Conteo de spoofing en asks |
| `spoofing_direction` | "BULLISH"/"BEARISH"/"NEUTRAL" |
| `spoofing_zones` | Lista de precios con spoofing detectado |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC

Spoofing detectado:

14:32:00 - Wall ask aparece @ $70,580, qty=15.0 BTC
14:32:15 - Wall ask actualizado @ $70,580, qty=15.0 BTC (sin cambios)
14:32:30 - Wall ask actualizado @ $70,580, qty=15.0 BTC
14:32:45 - Wall ask actualizado @ $70,580, qty=14.8 BTC (ligero ajuste)
14:33:00 - Wall ask actualizado @ $70,580, qty=0.3 BTC  ← Desapareció!
14:33:05 - Trades en zona: Solo 0.2 BTC executado

Análisis:
  - Wall existed: 14:32:00 → 14:33:00 = 60 segundos
  - Qty inicial: 15.0 BTC
  - Qty final: 0.3 BTC
  - Qty ejecutada: 0.2 BTC
  - Qty cancelada: 14.8 BTC (98.7% cancelada)
  - Precio en ese momento: $70,540
  - Distancia al wall: $70,580 - $70,540 = $40 (< $200)

  → SPOTTING CONFIRMADO!

spoofing_detected = True
spoofing_last = {
  "price": 70580,
  "side": "ask",
  "qty": 15.0,
  "disappeared_at": 1619350380000,
  "existed_seconds": 60,
  "pct_cancelled": 98.7
}
spoofing_direction = "BEARISH" (spoofing en ask = fake resistance = bearish)
spoofing_count_5m = 2
spoofing_zones = [70580, 70490]
```

**Interpretación:** Alguien colocó un wall ask de 15 BTC en $70,580 y lo canceló 1 minuto después ejecutando solo 0.2 BTC (2%). El 98% de la orden era fake. Esto es **spoofing bajista** porque creó ilusión de resistencia para mover el precio hacia abajo.

### 4.4 StackingDetector — Acumulación de Órdenes

#### Concepto

El **stacking** es lo opuesto al pulling: alguien está **agregando órdenes pasivas** repetidamente en un nivel, indicando intención de mantener ese precio o prepararse para un movimiento:

```
Stacking Bid: Compradores agregando órdenes en niveles más bajos
→ Sugiere acumulación bullish

Stacking Ask: Vendedores agregando órdenes en niveles más altos
→ Sugiere distribución bearish
```

#### Refreshing

El **refreshing** es cuando hay ejecución seguida de stacking en el mismo nivel — indica que el participante tiene intención de mantener el nivel:

```
Trade executado @ $70,500 → Luego stacking en $70,490, $70,480...
→ Alguien compró y ahora está colocando soporte más abajo
```

#### SAT ON BID/OFFER

**Sat on Bid** es stacking concentrado muy cerca del precio actual (<$100):

```
Sat on Bid: Stacking bid con zona cerca del precio (<$100)
→ Comprador institucional grande protegiendo su posición larga

Sat on Offer: Stacking ask con zona cerca del precio (<$100)
→ Vendedor institucional grande protegiendo su posición corta
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `stacking_bid_volume_5m` | Volumen de stacking bid en 5 min |
| `stacking_ask_volume_5m` | Volumen de stacking ask en 5 min |
| `stacking_dominant` | "BID"/"ASK"/"NEUTRAL" |
| `stacking_near_price` | Booleano: stacking <$200 del precio |
| `stacking_direction_signal` | "BULLISH" (bid stacking) / "BEARISH" (ask stacking) |
| `refreshing_active` | Booleano: refreshing detectado |
| `sat_on_bid` | Booleano: sat on bid activo |
| `sat_on_offer` | Booleano: sat on offer activo |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Precio actual: 70,520 USDT

Book changes en últimos 5 minutos:

14:30:15 - STACKING bid @ $70,490, qty +3.2 BTC
14:30:45 - STACKING bid @ $70,490, qty +2.8 BTC (mismo nivel)
14:31:15 - STACKING bid @ $70,470, qty +4.1 BTC
14:31:45 - STACKING bid @ $70,470, qty +3.5 BTC (mismo nivel)
14:32:15 - STACKING bid @ $70,450, qty +5.2 BTC
14:32:45 - Trade @ $70,500, qty=1.8 BTC (ejecución)
14:33:00 - STACKING bid @ $70,490, qty +2.9 BTC (refreshing!)
14:33:30 - STACKING bid @ $70,480, qty +1.8 BTC

Análisis:
  Zonas de stacking bid:
    $70,490: 3.2 + 2.8 + 2.9 = 8.9 BTC (con refreshing)
    $70,470: 4.1 + 3.5 = 7.6 BTC
    $70,450: 5.2 BTC

  Near price (>$200):
    $70,490 está a -$30 del precio → CERCA
    $70,470 está a -$50 del precio → MUY CERCA
    $70,450 está a -$70 del precio → MUY CERCA

  Stacking bid total: 8.9 + 7.6 + 5.2 = 21.7 BTC
  Stacking ask total: 0 BTC

  Refreshing:
    Nivel $70,490 tuvo stacking (8.9 BTC) + trade (1.8 BTC)
    → Alguien compró @ $70,500 y ahora stacking @ $70,490
    → refreshing_active = True

stacking_bid_volume_5m = 21.7 BTC
stacking_ask_volume_5m = 0
stacking_dominant = "BID"
stacking_near_price = True
stacking_direction_signal = "BULLISH"

sat_on_bid = True (stacking <$100: $70,490, $70,470, $70,450)
sat_on_offer = False
refreshing_active = True
```

**Interpretación:** Hay **acumulación institucional masiva** en los bids con 21.7 BTC de stacking en 5 minutos. Hay refreshing en $70,490 después de que alguien compró en $70,500, indicando intención de mantener el nivel. **Sat on Bid** activo confirma que hay un comprador institucional grande protegiendo soporte cerca del precio.

### 4.5 PullingDetector — Retiro de Liquidity

#### Concepto

El **pulling** es lo opuesto al stacking: órdenes que desaparecen sin ser executadas. Indica que alguien está **retirando liquidez**, potencialmente preparando el terreno para un movimiento:

```
Pulling Ask: Están retirando órdenes vendedoras
→ Sugiere движение alcista inminente (el camino se despeja)

Pulling Bid: Están retirando órdenes compradoras
→ Sugiere движение bajista inminente (el camino se despeja)
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `pulling_bid_volume_5m` | Volumen de pulling bid en 5 min |
| `pulling_ask_volume_5m` | Volumen de pulling ask en 5 min |
| `pulling_dominant` | "BID"/"ASK"/"NEUTRAL" |
| `pulling_near_price` | Booleano: pulling <$200 del precio |
| `pulling_direction_signal` | "BULLISH" (ask pulling) / "BEARISH" (bid pulling) |
| `pulling_zones` | Niveles donde se detectó pulling (por bin $100) |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Precio actual: 70,520 USDT

Book changes en últimos 5 minutos:

14:30:20 - PULLING bid @ $70,540, qty -4.5 BTC (nivel se vació)
14:30:50 - PULLING bid @ $70,520, qty -2.1 BTC
14:31:20 - PULLING bid @ $70,510, qty -3.8 BTC
14:31:50 - PULLING ask @ $70,550, qty -2.9 BTC
14:32:20 - PULLING ask @ $70,560, qty -5.4 BTC
14:32:50 - PULLING ask @ $70,570, qty -1.8 BTC

Análisis:
  Pulling bid total: 4.5 + 2.1 + 3.8 = 10.4 BTC
  Pulling ask total: 2.9 + 5.4 + 1.8 = 10.1 BTC

  Near price:
    $70,540 (pulling bid): -$20 del precio → MUY CERCA
    $70,520 (pulling bid): $0 del precio → EN EL PRECIO
    $70,510 (pulling bid): +$10 del precio → MUY CERCA

    $70,550 (pulling ask): +$30 del precio → MUY CERCA
    $70,560 (pulling ask): +$40 del precio → CERCA
    $70,570 (pulling ask): +$50 del precio → CERCA

pulling_bid_volume_5m = 10.4 BTC
pulling_ask_volume_5m = 10.1 BTC
pulling_dominant = "NEUTRAL" (muy parejo)
pulling_near_price = True

pulling_direction_signal = "NEUTRAL" (pulling similar en ambos lados)

pulling_zones = {
  "bid": [70540, 70520, 70510],
  "ask": [70550, 70560, 70570]
}
```

**Interpretación:** Hay **pulling balanceado** en ambos lados del libro, indicando que alguien está retirando órdenes tanto de bids como de asks. Esto típicamente precede un **range compression** antes de un movimiento direccional fuerte. El hecho de que el pulling sea parejo sugiere indecisión.

### 4.6 LTHTClassifier — Clasificación Temporal de Walls

#### Concepto

El **LTHT (Long Term High/Low) Classifier** clasifica los walls por su persistencia temporal:

| Clasificación | Duración | Significado |
|--------------|----------|-------------|
| VERY_SHORT | <2 min | Noise, puede ser spoofing |
| STHT | 2-10 min | Short-term, no confiable |
| LTHT | 10-30 min | Long-term, soporte/resistencia real |
| STRONG_LTHT | >30 min | Institutional, muy confiable |

#### Channeling

**Channeling** es cuando hay un LTHT bid Y un LTHT ask simultáneamente, formando un rango de trading:

```
LTHT Bid @ $70,400 (durante 25 min)
LTHT Ask @ $70,600 (durante 28 min)

→ Channel de $70,400 a $70,600
→ channeling_active = True
→ channeling_range = $200
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `ltht_bid_levels` | Lista de walls bid clasificados como LTHT |
| `ltht_ask_levels` | Lista de walls ask clasificados como LTHT |
| `ltht_count_bid` | Cantidad de LTHT bids |
| `ltht_count_ask` | Cantidad de LTHT asks |
| `channeling_active` | Booleano: hay LTHT bid Y LTHT ask |
| `channeling_high` | Precio del LTHT ask |
| `channeling_low` | Precio del LTHT bid |
| `channeling_range` | Diferencia high - low |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC

Walls con tiempo de vida:

Bid Wall @ $70,400:
  - Appeared: 14:05:00
  - Last update: 14:32:00
  - Duración: 27 minutos
  → Clasificación: LTHT

Bid Wall @ $70,380:
  - Appeared: 14:28:00
  - Last update: 14:33:00
  - Duración: 5 minutos
  → Clasificación: STHT

Ask Wall @ $70,600:
  - Appeared: 14:07:00
  - Last update: 14:30:00
  - Duración: 23 minutos
  → Clasificación: LTHT

Ask Wall @ $70,630:
  - Appeared: 14:25:00
  - Last update: 14:25:00
  - Duración: 10 minutos
  → Clasificación: STHT

ltht_bid_levels = [{"price": 70400, "qty": 12.3, "duration_min": 27}]
ltht_ask_levels = [{"price": 70600, "qty": 15.8, "duration_min": 23}]

ltht_count_bid = 1
ltht_count_ask = 1

channeling_active = True
channeling_high = 70600
channeling_low = 70400
channeling_range = 200
```

**Interpretación:** Hay un **canal** de $70,400 a $70,600 formado por walls LTHT en ambos lados. Esto indica acumulación institucional en ambos extremos del rango. El canal de $200 de rango con 23-27 minutos de persistencia es un patrón de consolidación que frecuentemente precede un breakout.

### 4.7 LayeringDetector — Detección de Layering

#### Concepto

El **layering** es una forma de manipulación donde alguien coloca múltiples órdenes a diferentes precios para crear la ilusión de orden en el libro:

```
Layering Estático:
  Bid @ $70,490: 2.0 BTC
  Bid @ $70,480: 2.5 BTC
  Bid @ $70,470: 3.0 BTC
  → 3+ niveles consecutivos con qty > 2× promedio

Layering Dinámico:
  Bid wall que sigue al precio (+/- 30% de qty, >$50 de movimiento)
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `layering_static_bid` | Booleano: layering estático en bids |
| `layering_static_ask` | Booleano: layering estático en asks |
| `layering_static_bid_levels` | Niveles del layering estático bid |
| `layering_static_ask_levels` | Niveles del layering estático ask |
| `layering_dynamic_active` | Booleano: layering dinámico activo |
| `layering_dynamic_side` | "bid"/"ask" |
| `layering_dynamic_direction` | "DRIVING_UP"/"DRIVING_DOWN" |
| `layering_signal` | "BULLISH"/"BEARISH"/"NONE" |

### 4.8 ExhaustionDetector — Zonas de Baja Liquidity

#### Concepto

La **exhaustion** ocurre cuando hay muy poca liquidez en una zona, típicamente indicando que un movimiento rápido es inminente:

```
Exhaustion Arriba: Pocos asks entre precio actual y ATH
→ Fast move UP possible (poco阻力)

Exhaustion Abajo: Pocos bids entre precio actual y ATL
→ Fast move DOWN possible (poco soporte)
```

#### Detección

```
Parámetros:
  CONSECUTIVE_LEVELS = 3    # 3 niveles consecutivos
  EXHAUSTION_RATIO = 0.2     # qty < 20% del promedio = exhaustion

Lógica:
  - Calcular qty promedio de niveles recientes
  - Si 3+ niveles consecutivos tienen qty < 20% del promedio
  → exhaustion detectada
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `exhaustion_above` | Booleano: exhaustion sobre el precio |
| `exhaustion_below` | Booleano: exhaustion bajo el precio |
| `exhaustion_nearest_above` | Precio del nivel de exhaustion más cercano arriba |
| `exhaustion_nearest_below` | Precio del nivel de exhaustion más cercano abajo |
| `exhaustion_signal` | "FAST_MOVE_UP_POSSIBLE"/"FAST_MOVE_DOWN_POSSIBLE"/"BOTH" |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Precio actual: 70,520 USDT

Qty promedio de niveles bid últimos 20: 3.5 BTC
Exhaustion threshold: 3.5 × 0.2 = 0.7 BTC

Niveles sobre el precio (asks):
  $70,530: 2.1 BTC → sobre threshold
  $70,540: 0.5 BTC → bajo threshold! ⚠️
  $70,550: 0.3 BTC → bajo threshold! ⚠️
  $70,560: 0.4 BTC → bajo threshold! ⚠️
  $70,570: 1.8 BTC → sobre threshold
  $70,580: 2.5 BTC → sobre threshold
  $70,590: 0.6 BTC → bajo threshold! ⚠️
  $70,600: 3.2 BTC → sobre threshold

Niveles bajo el precio (bids):
  $70,510: 4.2 BTC → sobre threshold
  $70,500: 3.8 BTC → sobre threshold
  $70,490: 0.9 BTC → bajo threshold! ⚠️
  $70,480: 0.4 BTC → bajo threshold! ⚠️
  $70,470: 0.3 BTC → bajo threshold! ⚠️
  $70,460: 0.5 BTC → bajo threshold! ⚠️
  $70,450: 2.1 BTC → sobre threshold

Exhaustion zones:
  Arriba: $70,540-$70,590 (4 niveles consecutivos < 0.7 BTC)
  Abajo: $70,490-$70,460 (4 niveles consecutivos < 0.7 BTC)

exhaustion_above = True
exhaustion_below = True
exhaustion_nearest_above = 70540
exhaustion_nearest_below = 70490
exhaustion_signal = "BOTH"

Nearest exhaustion above: $70,540 (+$20 del precio)
Nearest exhaustion below: $70,490 (-$30 del precio)
```

**Interpretación:** Hay **exhaustion en ambos lados** del libro. Una zona de 4 niveles con menos del 20% de la liquidity promedio existe $20 arriba y $30 abajo del precio. Esto típicamente precede un **volatility squeeze** — cuando el precio está atrapado entre dos zonas de baja liquidez, cualquier ruptura tende a ser rápida y decisive.

### 4.9 PassiveAbsorptionDetector — Absorción Pasiva

#### Concepto

La **absorción pasiva** es cuando un nivel mantiene su cantidad (o incluso aumenta) mientras trades se executan en él. Indica que hay un participante grande absorbiendo volumen sin mover el precio:

```
Nivel @ $70,500:
  Snapshot 1: qty = 10.0 BTC
  Trades executados: 5.2 BTC
  Snapshot 2: qty = 9.8 BTC  ← Se mantuvo! (9.8 ≈ 10.0 - 5.2 × tolerancia)

→ Absorción pasiva detectada!
```

#### Parámetros

```
ABSORPTION_QTY_TOLERANCE = 10%  # qty se mantiene ±10%
ABSORPTION_MIN_TRADE_VOL = 0.5 BTC  # Trade mínimo para contar
ABSORPTION_WINDOW = 30s  # Ventana de observación
```

#### SAT ON BID/OFFER

**Sat on Bid** es absorción pasiva concentrada muy cerca del precio (<$100). Es una de las señales más fuertes de acumulación institucional.

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `passive_absorption_active` | Booleano: absorción pasiva activa |
| `sat_on_bid` | Booleano: sat on bid (<$100 del precio) |
| `sat_on_offer` | Booleano: sat on offer (<$100 del precio) |
| `sat_on_bid_price` | Precio del nivel sat on bid |
| `sat_on_offer_price` | Precio del nivel sat on offer |
| `passive_absorption_volume_bid` | Volumen absorbido en bids |
| `passive_absorption_volume_ask` | Volumen absorbido en asks |
| `passive_absorption_direction` | "BULLISH"/"BEARISH"/"NONE" |

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Precio actual: 70,520 USDT

Book changes en ventana de 30 segundos:

14:35:00 - Snapshot @ $70,490, qty=12.0 BTC
14:35:05 - Trade @ $70,490, 2.3 BTC executed
14:35:10 - Trade @ $70,490, 1.8 BTC executed
14:35:15 - Trade @ $70,490, 0.9 BTC executed
14:35:20 - Trade @ $70,490, 2.1 BTC executed
14:35:25 - Trade @ $70,490, 1.5 BTC executed
14:35:28 - Snapshot @ $70,490, qty=11.9 BTC

Análisis:
  Total executado: 8.6 BTC
  Qty inicial: 12.0 BTC
  Qty final: 11.9 BTC
  Diferencia: +0.3 BTC (subió!)
  
  Expected qty si no hubiera absorción: 12.0 - 8.6 = 3.4 BTC
  Qty real: 11.9 BTC
  
  → 11.9 es muito más que 3.4 (incluso mayor que inicial)
  → ABSORCIÓN PASIVA confirmad!

  Distancia al precio: $70,490 - $70,520 = -$30 (<$100)

  → SAT ON BID activo!

passive_absorption_active = True
sat_on_bid = True
sat_on_bid_price = 70490
passive_absorption_volume_bid = 8.6 BTC
passive_absorption_direction = "BULLISH"
```

**Interpretación:** Hay **Sat on Bid** en $70,490 con 8.6 BTC de volumen absorbido mientras el precio cayó solo $30 desde el nivel. Esto indica que un comprador institucional grande está absorbiendo toda la venta sin mover el precio significativamente — una señal extremely bullish.

### 4.10 FlippingDetector — Cambio del Lado Dominante

#### Concepto

El **flipping** ocurre cuando el lado dominante del orderbook cambia rápidamente:

```
Bid wall @ $70,400: 15.0 BTC
Ask wall @ $70,600: 15.0 BTC
→ Equilibrado inicialmente

Bid wall @ $70,400: 5.0 BTC (cayó 67%)
Ask wall @ $70,600: 20.0 BTC (subió 33%)
→ FLIP a ask dominante
```

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `flipping_detected` | Booleano: flipping activo (<5 min) |
| `flipping_direction` | "TO_BID"/"TO_ASK" |

### 4.11 PayMovementDetector — Movimientos Rápidos

#### Concepto

Un **paid move** es un movimiento de precio que atraviesa múltiples niveles con relativa facilidad, indicando que el camino está "pagado" ( liquidity proporcionada por el agresor):

```
Precio atraviesa $70,400 → $70,500 con 45 BTC de volumen en 30 segundos
→ Paid move detected
→ El participante grande "pagó" por atravesar esos niveles
```

---

## 5. Resumen de Indicadores por Módulo

### Tabla Completa

| Indicador | Módulo | Tipo | Descripción |
|-----------|--------|------|-------------|
| `vwap_session` | general | float | VWAP intra-día |
| `price_above_vwap_session` | general | bool | Precio sobre VWAP sesión |
| `vwap_{period}` | general | float | VWAP de período (monthly, annual, etc.) |
| `vpoc_{tf}` | general | float | VPOC del timeframe |
| `vah_{tf}` | general | float | Value Area High |
| `val_{tf}` | general | float | Value Area Low |
| `volume_{tf}` | general | float | Volumen última barra cerrada (BTC). TFs: 5m/15m/1h/4h/1D |
| `volume_{tf}_avg` | general | float | Promedio rolling del lookback (5m→3d, 15m/1h→15d, 4h→30d, 1D→90d) |
| `volume_{tf}_sma_short` | general | float | SMA(6) del volumen — tendencia corta |
| `volume_{tf}_sma_long` | general | float | SMA(24) del volumen — tendencia larga |
| `volume_{tf}_zscore` | general | float | Z-score: desviaciones estándar del promedio |
| `volume_{tf}_percentile` | general | int | Rank-based percentil (0-100), robusto contra outliers |
| `volume_{tf}_atr` | general | float | ATR de volumen: volatilidad entre barras consecutivas |
| `volume_{tf}_unusual` | general | bool | Spike puntual: z > 2 OR percentil ≥ 99 |
| `volume_{tf}_increasing` | general | str | Tendencia: SURGE/RISING/NORMAL/DECLINING/DRY (ratio SMA6/SMA24) |
| `volume_{tf}_regime` | general | str | Régimen: EXPLOSIVE(≥P95)/HIGH(≥P75)/NORMAL(≥P25)/LOW(≥P10)/DEAD |
| `volume_{tf}_lookback` | general | str | Label del periodo de referencia ("3d", "15d", "30d", "90d") |
| `trades_{tf}` | general | int | Trades última barra cerrada |
| `trades_{tf}_avg` | general | float | Promedio rolling del lookback |
| `trades_{tf}_zscore` | general | float | Z-score del trade count |
| `trades_{tf}_percentile` | general | int | Rank-based percentil (0-100) |
| `trades_{tf}_unusual` | general | bool | Spike puntual de trades (z > 2 OR p99) |
| `trades_{tf}_increasing` | general | str | Tendencia: SURGE/RISING/NORMAL/DECLINING/DRY |
| `trades_{tf}_regime` | general | str | FRENZY(≥P95)/ACTIVE(≥P75)/NORMAL(≥P25)/QUIET(≥P10)/DEAD |
| `trades_{tf}_vol_divergence` | general | str | WHALE (vol↑ trades↓) / RETAIL (trades↑ vol↓) / NEUTRAL |
| `trades_{tf}_lookback` | general | str | Label del periodo de referencia ("3d", "15d", "30d", "90d") |
| `bar_stats_{tf}_current` | general | dict | Stats de barra actual (DEPRECADO — solo bar_stats_4h_history usado) |
| `oi_current` | general | float | Open Interest actual |
| `oi_trend` | general | str | "rising"/"falling"/"flat" |
| `delta_{tf}` | orderflow | float | Delta de barra cerrada |
| `delta_current_{tf}` | orderflow | float | Delta de barra en curso |
| `delta_ratio_24bars_{tf}` | orderflow | float | Ratio delta acum / vol 24 barras |
| `cvd_{tf}` | orderflow | float | Cumulative Volume Delta |
| `cvd_divergence_{tf}` | orderflow | str | "BULLISH"/"BEARISH"/None |
| `absorption_buy_{tf}` | orderflow | bool | Absorción compradora activa |
| `absorption_sell_cluster_{tf}` | orderflow | bool | Cluster de absorción sellers (P1) |
| `imbalance_buy_count_{tf}` | orderflow | int | Conteo imbalances compradores |
| `imbalance_stacked_buy_{tf}` | orderflow | bool | Stacked buy (≥3 imbalances) |
| `aggressive_whale_dominance` | orderflow | str | "BUY"/"SELL"/"NEUTRAL" |
| `aggressive_burst_detected` | orderflow | bool | Burst de whales en <60s |
| `sweep_detected` | orderflow | bool | Sweep activo (<30s) |
| `trapped_longs_active_{tf}` | orderflow | bool | Longs atrapados |
| `liq_cascade_active` | orderflow | bool | Cascade de liquidaciones |
| `nearest_bid_wall` | depth | dict | Wall bid más cercano |
| `nearest_ask_wall` | depth | dict | Wall ask más cercano |
| `wall_dominant` | depth | str | "BID"/"ASK"/"NEUTRAL" |
| `spoofing_detected` | depth | bool | Spoofing activo (<2 min) |
| `stacking_direction_signal` | depth | str | "BULLISH"/"BEARISH" |
| `sat_on_bid` | depth | bool | Sat on bid activo |
| `sat_on_offer` | depth | bool | Sat on offer activo |
| `ltht_count_bid` | depth | int | Walls LTHT en bids |
| `channeling_active` | depth | bool | Channel activo |
| `exhaustion_signal` | depth | str | "FAST_MOVE_UP_POSSIBLE", etc. |
| `passive_absorption_active` | depth | bool | Absorción pasiva activa |

---

## 6. Interacción Entre Módulos

### 6.1 Cómo 3.1 consume datos de 3.0

El OrderFlowModule consulta el registry para acceder a indicadores del GeneralModule:

```python
# En OrderFlowModule
vwap = self.registry.get("general", "vwap_session")
# → Usa VWAP para LevelRejectionCalculator

# En LevelRejectionCalculator
self.registry.get("general", "vwap_session")
self.registry.get("general", "ohlcv_4h_close")
```

### 6.2 Cómo 3.2 consume trades del aggregator

El DepthModule correlaciona cambios del orderbook con trades del stream:

```python
# En BookTracker
async def on_depth_snapshot(self, snapshot):
    # Recibe snapshot del orderbook
    # Compara con anterior
    # Clasifica cambios
    for listener in self._listeners:
        listener.on_book_changes(changes, trades_buffer)
```

### 6.3 Ejemplo de Señal Compuesta

```
Sweep detectado (3.1):
  sweep_detected = True
  sweep_direction = "BUY"
  sweep_price_range = $40

Wall detectado (3.2):
  nearest_bid_wall = {"price": 70500, "qty": 15.2}
  wall_dominant = "BID"

→ CONFLUENCIA: Sweep alcista hacia wall de bid
→ El precio barrió liquidity en bids y encontró soporte en wall
→ Señal compost: momentum bullish con soporte confirmado
```

---

## 7. Warnings y Limitaciones

### 7.1 Warnings de Datos

**WARNING 1: Latencia del Orderbook**

El stream `depth@100ms` tiene ~100ms de latencia inherente. En markets muy rápidos, esto puede significar que los walls "desaparecieron" en el momento que el snapshot llega.

**WARNING 2: Depth Module solo disponible en modo `full`**

Los indicadores de profundidad (walls, spoofing, stacking, sat_on_bid, etc.) **NO están disponibles** en backtest modo `fast` o `precise`. Solo están disponibles cuando hay datos de `depth_snapshots` (DepthHFRecorder).

**WARNING 3: OI Tracker tiene delay de 60s**

El Open Interest se polllea cada 60 segundos via REST. Las señales de OI pueden llegar con hasta 60 segundos de delay.

**WARNING 4: Sweep Detection tiene ventana de 100ms**

Sweeps que duran menos de 100ms pueden no ser detectados si el snapshot llega en un momento equivocado.

**WARNING 5: Absorción requiere ≥5 barras de historia**

El detector de absorción necesita al menos 5 barras de historial para calcular el threshold dinámico. Al inicio de la sesión puede haber falsos positivos.

### 7.2 Limitaciones Conocidas

| Limitación | Descripción | Impacto |
|------------|-------------|---------|
| Sin datos de nivel 2 completo | Solo snapshots cada 100ms | Puede perder detalles entre snapshots |
| spoofing_detected esboleano | No hay granularidad de fuerza | Spoofing de 2 BTC y 50 BTC se marcan igual |
| sat_on_bid no distingue duración | Un wall de 5min y uno de 30min se marcan igual | Duración del wall importa |
| LTHT classifier usa tiempo simple | No considera volumen del wall | Wall grande de 5min puede ser más relevante que wall pequeño de 30min |

---

## 8. Recomendaciones de Uso

### 8.1 Mejores Señales por Tipo de Estrategia

| Estrategia | Indicadores más relevantes |
|------------|---------------------------|
| Scalping 5m | delta_current_5m, absorption_sell_cluster_5m, sat_on_bid, sweep |
| Intraday 15m/1h | cvd_divergence, trapped_longs/shorts, imbalance_stacked |
| Swing 4h | delta_ratio_24bars_4h, oi_trend_4h, liq_cascade, channeling |
| Breakout | exhaustion_signal, stacking_near_price, level_rejection |

### 8.2 Configuración para different Market Conditions

**Mercado Lateral (RANGE):**
- Enfoque en: sat_on_bid, exhaustion, imbalances
- Filtrar: aggressive_burst, sweeps (ruidosos en range)
- Buscar: absorción en bordes del rango

**Mercado con Tendencia (TRENDING):**
- Enfoque en: delta_4h, delta_ratio_24bars, OI alignment
- Filtrar: exhaustion (normal en trending)
- Buscar: momentumcontinuación con OI subiendo

**Transición (TRANSITION):**
- Enfoque en: spoofing, trapped, level_rejection
- Filtrar: signals directionales (inciertos)
- Buscar: reversión en extremos de rango

### 8.3 Combinaciones de Señales más Fuertes

| Combinación | Señal |
|------------|-------|
| sat_on_bid + absorption_sell_cluster | Compra institucional sin presión vendedora |
| stacking_bid + pulling_ask | Limpieza de liquidez para suba |
| sweep + nearest_bid_wall | Sweep hacia soporte que sostiene |
| exhaustion_both + sat_on_bid | Volatility squeeze + acumulación |
| spoofing_ask + cvd_divergence_bearish | Fake resistance + divergencia |
| trapped_shorts + level_rejection_long | Shorts atrapados en resistencia que rechaza |

---

## 9. Puntos a Mejorar

### 9.1 Mejoras Prioritarias

1. **Granularidad de spoofing:**
   - Currently: booleano
   - Proposal: incluir qty del wall, duración, % cancelado
   - Impacto: mejor diferenciación de señales

2. **Sat on Bid con duración:**
   - Currently: booleano sin duración
   - Proposal: agregar "sat_on_bid_duration" y thresholds
   - Impacto: distinguir acumulación de 5min vs institucional de 1h

3. **LTHT con volumen ponderado:**
   - Currently: solo tiempo
   - Proposal: clasificar por tiempo × qty
   - Impacto: walls grandes de 10min más relevantes que pequeños de 30min

4. **Footprint en tiempo real:**
   - Currently: solo al cierre de barra
   - Proposal: footprint parcial por snapshot
   - Impacto: detectar imbalances intra-barra

### 9.2 Mejoras Secundarias

5. **Exhaustion con profundidad:**
   - Currently: solo binario above/below
   - Proposal: distancia hasta zona de exhaustion
   - Impacto: filtrar exhaustion lejanas

6. **Pay Movement Detection:**
   - Currently: existe detector pero no está integrado
   - Proposal: integrar como señal de momentum
   - Impacto: confirmar tendencias con "pagos" institucionales

7. **Cross-module scoring:**
   - Proposal: score combinado de 3.0 + 3.1 + 3.2
   - Impacto: visión unificada de todas las señales

---

## 10. Conclusión

### 10.1 Validez del Sistema

Los tres módulos de indicadores representan un sistema robusto y comprehensivo para analizar BTCUSDT desde múltiples perspectivas:

**Fortalezas:**
1. **Completitud:** 90+ indicadores cubriendo precio, volumen, orderbook, y flujo institucional
2. **Arquitectura modular:** Cada módulo es independiente, facilitando debugging y testing
3. **Listener pattern:** BookTracker permite agregar detectores sin modificar el core
4. **Señales compuestas:** La interacción entre módulos produce señales más robustas

**Debilidades:**
1. **Dependencia de datos:** Módulo 3.2 requiere depth snapshots que no siempre están disponibles
2. **Latencia:** 100ms del orderbook puede perder eventos rápidos
3. **Overload de señales:** 90+ indicadores puede llevar a "paralysis by analysis"

### 10.2 Estado Actual

| Componente | Estado | Confiabilidad |
|------------|--------|---------------|
| GeneralModule 3.0 | ✅ Estável | Alta |
| OrderFlowModule 3.1 | ✅ Estável | Alta |
| DepthModule 3.2 | ✅ Estável | Media (solo en full) |
| BookTracker | ✅ Estável | Alta |
| Absorption, Sweep, Trapped | ✅ Estável | Alta |
| Wall, Spoofing, Stacking | ✅ Estável | Media |
| LTHT, Layering | ✅ Estável | Media |
| Exhaustion, Flipping | ⚠️ En desarrollo | Baja (pocos users) |

### 10.3 Recomendación Final

El sistema de indicadores de RTB-Flow es **válido para uso en producción** con las siguientes cautelas:

1. **Modo `full` requerido** para señales de profundidad
2. **Confirmação com múltiples fuentes** antes de operar
3. **Paper trading** por 2-4 semanas antes de capital real
4. **Monitoreo contínuo** de señales vs resultados

El verdadero poder del sistema no está en indicadores individuales, sino en la **combinación de señales** de múltiples módulos que confirmam una tesis.

---

## 11. Documentación Relacionada

Para información sobre componentes específicos del sistema, consulta estos documentos:

| Documento | Descripción | Ubicación |
|-----------|-------------|-----------|
| **CLAUDE.md** | Documentación principal del proyecto, arquitectura y comandos | `/CLAUDE.md` |
| **DOM_FOOTPRINT.md** | Especificación técnica del DOM visual y Footprint | `/docs/DOM_FOOTPRINT.md` |
| **SIGNAL_ENGINE.md** | Motor de señales, evaluación de contexto y triggers | `/docs/SIGNAL_ENGINE.md` |
| **AI_MODULE.md** | AI Analysis Engine y generación de reportes | `/docs/AI_MODULE.md` |
| **DEPTH_AND_SUPERVISOR.md** | DepthRecorders y Supervisor 24/7 | `/docs/DEPTH_AND_SUPERVISOR.md` |

### Cambios Recientes (Abril 2026)

**DOM Footprint Visual:**
- Agregadas columnas BUYS/SELLS/DELTA/VOL al DOM
- Barras visuales proporcionales en BIDS/ASKS/VOL
- Heatmap en BUYS/SELLS según intensidad
- Tabla de Órdenes Agresivas movida al panel izquierdo
- Filtro de threshold configurable (≥0.001 a ≥1.0 BTC)

Ver `/docs/DOM_FOOTPRINT.md` para especificación completa.

---

*Documento generado: 26 de marzo 2026*
*Versión: RTB-Flow v1.0*
*Autor: Sistema de Documentación Técnica RTB-Flow*
*Última actualización: 1 de abril 2026*
