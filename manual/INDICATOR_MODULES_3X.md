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
| `value_area_state_{tf}` | `"ABOVE_VA"` / `"BELOW_VA"` / `"INSIDE_VA"` — estado categórico del precio vs el Value Area completo (VAH/VAL). Ausente (no publicado) durante warmup, nunca `0.0`/default. |

Where {tf} = 4h, 1D, 1W, 1M, 6M, 1Y

**Caveat de `value_area_state_{tf}` — estado intrabar, NO bar-stable:** se recalcula en
CADA trade (como `vpoc_{tf}_position`/`vah_{tf}_position`/`val_{tf}_position`), no solo
al cierre de barra. Puede flickear varias veces mientras el precio oscila cerca de
VAH/VAL dentro de la misma vela — a diferencia de indicadores de cierre de barra como
`cvd_divergence_{tf}`, que solo cambian una vez por barra cerrada. Diseñar YAMLs
teniendo en cuenta esta diferencia de granularidad (ej: combinarlo con un indicador
de confirmación de cierre de barra si se necesita estabilidad).

**Impacto en el cache Cribado (Nautilus):** publicar `value_area_state_{tf}` modifica
`backend_nautilus/indicators/general/volume_profile.py`, lo cual bumpea el
`code_hash` que usa el cache de Cribado (`_compute_hash_for_backend_nautilus()` en
`backend_nautilus/backtest/cache.py`, hashea todos los `.py` de
`backend_nautilus/indicators/general/`). Cualquier cache Cribado existente queda
stale y se auto-rechaza (fail-closed) — correr `build_cache_nautilus.py` de nuevo
después de mergear este cambio.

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

#### Ventana de Acumulación por TF (DELTA_ACCUM_BARS_BY_TF)

La ventana de acumulación ya **no es fija en 24 barras** para todos los timeframes.
Cada TF tiene su propia ventana calibrada al horizonte operativo real:

| TF | Barras | Horizonte | Rol | Justificación |
|----|--------|-----------|-----|---------------|
| 5m | 96 | ≈ 8h | Scalping | Cubre una sesión completa (Asia+Europa o Europa+NY). 24 barras = 2h era demasiado corto para leer el sesgo de sesión en scalping. |
| 15m | 64 | ≈ 16h | Intradía | Día completo con 2 sesiones. Permite leer el flujo de apertura, desarrollo y cierre. |
| 1h | 24 | ≈ 1d | Intradía | Un día operativo completo. Sesgo intradía sólido sin volverse macro. |
| 4h | 42 | ≈ 7d | Contexto/IA | Semana completa de swings. Usado como filtro de posiciones y por el AI Analysis Engine. |
| 1D | 30 | ≈ 1m | Macro/IA | Ciclo mensual completo. Exclusivo para el AI Analysis Engine (mediano plazo). |

**Seed histórico al arrancar:** `OrderFlowModule.initialize()` descarga klines REST de Binance
y pre-carga el `DeltaCalculator` para que los acumulados estén disponibles desde el primer minuto.
Usa `taker_buy_base_asset_volume` (índice 9) como volumen comprador y `total - taker_buy` como vendedor.

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `delta_{tf}` | Delta de la barra cerrada |
| `delta_current_{tf}` | Delta parcial de la barra en curso |
| `delta_buy_volume_{tf}` | Volumen comprador de la última barra cerrada |
| `delta_sell_volume_{tf}` | Volumen vendedor de la última barra cerrada |
| `delta_ratio_{tf}` | Ratio buy/sell barra cerrada |
| `delta_dominance_{tf}` | "BUYERS"/"SELLERS"/"NEUTRAL" |
| `delta_strength_{tf}` | Fuerza del delta en % del volumen total |
| `delta_accum_24bars_{tf}` | Suma de deltas de la ventana del TF (nombre legacy) |
| `delta_accum_24bars_{tf}_n` | Nº real de barras en el historial |
| `delta_ratio_24bars_{tf}` | Ratio delta acum / vol total de la ventana |
| `delta_accum_window_{tf}` | Ventana configurada (barras) |
| `delta_accum_horizon_{tf}` | Label legible del horizonte ("8h", "16h", "1d", "7d", "1m") |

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

Acumulado ventana 5m (96 barras ≈ 8h — sesión completa):
  delta_accum_24bars_5m = +1,234.5 BTC      ← clave legacy, ventana real = 96 barras
  delta_accum_24bars_5m_n = 96              ← historial lleno (arranque con seed)
  volume_total_ventana_5m = 3,456.7 BTC
  delta_ratio_24bars_5m = 1,234.5 / 3,456.7 = 0.357

  delta_accum_window_5m = 96
  delta_accum_horizon_5m = "8h"

```

**Interpretación:** El delta actual de +143.4 BTC con ratio 0.63 indica presión compradora fuerte en esta barra de 5 minutos. El ratio de ventana 0.357 muestra que en las últimas **8 horas** (sesión completa) los compradores han dominado ligeramente — sesgo de sesión alcista confirmado para scalping.

### 3.2 CVDCalculator — Cumulative Volume Delta

**Archivo:** `backend/indicators/orderflow/cvd.py`

#### Concepto

El **CVD (Cumulative Volume Delta)** acumula el delta de cada trade continuamente, creando una línea que representa el flujo neto de volumen comprador vs vendedor:

```
CVD = Σ(delta_de_cada_trade) = Σ(buy_volume - sell_volume)
```

A diferencia del delta por barra (que se reinicia en cada vela), el CVD es continuo. Cada trade que llega del stream `aggTrade` se procesa así:

```python
# Si el buyer es el maker (seller agresivo que "hit" el bid):
delta = -qty

# Si el seller es el maker (buyer agresivo que "hit" el ask):
delta = +qty

# El delta se acumula en TODOS los timeframes simultáneamente:
self._cvd[tf] += delta  # para cada tf en [5m, 15m, 1h, 4h, 1D]
```

#### Horizonte de Acumulación — Histórico Variable por Timeframe

El CVD almacena un historial de barras cerradas por timeframe. La cantidad de barras NO es fija — varía según el horizonte operativo del timeframe. Este mapa es **unificado** con `DELTA_ACCUM_BARS_BY_TF` para que el contexto sea consistente entre todos los indicadores acumulativos:

```python
CVD_HISTORY_BARS = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}
```

| Timeframe | Barras almacenadas | Horizonte real | Rol |
|-----------|-------------------|----------------|-----|
| 5m | 96 barras | ≈ 8 horas | Scalping (sesión completa Asia+EU o EU+US) |
| 15m | 64 barras | ≈ 16 horas | Intradía (día operativo completo) |
| 1h | 24 barras | ≈ 1 día | Intradía-L (un día de contexto) |
| 4h | 42 barras | ≈ 7 días | Contexto (semana completa de swings) |
| 1D | 30 barras | ≈ 1 mes | Macro (ciclo mensual) |

**¿Qué se almacena en cada entrada del historial?**

```python
{
    "timestamp": period_start,   # inicio de la barra (ms)
    "cvd_value": self._cvd[tf],  # CVD acumulado al CIERRE de la barra
    "price": self._current_price  # precio actual en ese momento
}
```

El historial es un `deque(maxlen=N)` — cuando se llena, descarta la más antigua automáticamente (FIFO).

**Regla de diseño:** Al crear un nuevo indicador acumulativo, reutilizar este mapa de barras. Solo desviarse si la lógica del indicador lo requiere explícitamente (documentar el porqué).

#### Reset Selectivo por Timeframe

El CVD **NO** resetea todos los timeframes juros a medianoche. Cada timeframe tiene su propio ciclo de acumulación alineado con su horizonte operativo:

| Tipo de reset | Frecuencia | Cuándo | Timeframes que resetea | Valor después |
|---------------|-----------|--------|----------------------|---------------|
| **Diario** | Cada medianoche UTC | 00:00 UTC todos los días | 5m, 15m | 0.0 |
| **Semanal** | Cada lunes | 00:00 UTC lunes | 1h | 0.0 |
| **Trimestral** | Cada 3 meses | 00:00 UTC 1 Ene, 1 Abr, 1 Jul, 1 Oct | 4h, 1D | 0.0 |

**Cadena de llamadas:**

```
main._daily_reset_utc() [cada medianoche UTC]
  │
  ├── IndicatorRegistry.reset_daily()
  │     └── OrderFlowModule.reset_daily()
  │           ├── DeltaCalculator.reset_daily()
  │           └── CVDCalculator.reset_daily()      ← resetea 5m, 15m
  │
  ├── [si es lunes] IndicatorRegistry.reset_weekly()
  │     └── OrderFlowModule.reset_weekly()
  │           └── CVDCalculator.reset_weekly()      ← resetea 1h
  │
  └── [si es trimestre nuevo] IndicatorRegistry.reset_quarterly()
        └── OrderFlowModule.reset_quarterly()
              └── CVDCalculator.reset_quarterly()   ← resetea 4h, 1D
```

**Nota sobre el historial:** El reset pone `_cvd[tf] = 0.0` pero NO borra el historial (`_history`). Esto permite que la detección de divergencia y dirección sigan funcionando porque usan las últimas 10/3 barras del historial, que no fueron afectadas por el reset.

**Nota sobre el CVD de 1D:** Antes de esta corrección, el 1D CVD se reseteaba diariamente, lo que significaba que acumulaba solo ~24h — idéntico al 5m. Ahora acumula ~1 mes antes de resetear, dándole contexto real de horizonte macro.

#### Detección de Divergencia — Algoritmo Completo

El CVD detecta **divergencias** entre el flujo de volumen acumulado y el precio. Una divergencia ocurre cuando el precio y el CVD se mueven en direcciones opuestas en puntos de inflexión locales.

**Requisitos mínimos:** 10 barras de historial. Si hay menos, retorna `None`.

**Algoritmo:**

```python
def check_divergence(timeframe):
    bars = list(self._history[timeframe])
    if len(bars) < 10:
        return {"divergence": None, "bars_ago": 0, "strength": None}

    # 1. Tomar las últimas 10 barras
    last_10 = bars[-10:]
    prices = [b["price"] for b in last_10]
    cvds = [b["cvd_value"] for b in last_10]

    # 2. Buscar mínimos locales (un punto más bajo que sus vecinos)
    min_indices = [i for i in range(1, len(prices)-1)
                   if prices[i] < prices[i-1] and prices[i] < prices[i+1]]

    # 3. Buscar máximos locales (un punto más alto que sus vecinos)
    max_indices = [i for i in range(1, len(prices)-1)
                   if prices[i] > prices[i-1] and prices[i] > prices[i+1]]

    # 4. Divergencia Alcista: precio hace Lower Low pero CVD hace Higher Low
    if len(min_indices) >= 2:
        i1, i2 = min_indices[-2], min_indices[-1]
        if prices[i2] < prices[i1] and cvds[i2] > cvds[i1]:
            divergence = "BULLISH"
            bars_ago = len(last_10) - 1 - i2

    # 5. Divergencia Bajista: precio hace Higher High pero CVD hace Lower High
    if len(max_indices) >= 2 and divergence is None:
        i1, i2 = max_indices[-2], max_indices[-1]
        if prices[i2] > prices[i1] and cvds[i2] < cvds[i1]:
            divergence = "BEARISH"
            bars_ago = len(last_10) - 1 - i2
```

**Visualmente:**

```
Divergencia Bajista:
  Precio:  HH ─────────── HH  (higher high)    ↗ precio sube
  CVD:     LH ─────────── LH  (lower high)     ↘ CVD baja
                    ↑
            La presión compradora se está agotando
            aunque el precio siga subiendo

Divergencia Alcista:
  Precio:  LL ─────────── LL  (lower low)      ↘ precio baja
  CVD:     HL ─────────── HL  (higher low)     ↗ CVD sube
                    ↑
            La presión vendedora se está agotando
            aunque el precio siga bajando
```

#### Fuerza de la Divergencia (Strength)

Después de detectar la divergencia, se clasifica su fuerza según la antigüedad:

```python
strength = "STRONG" if bars_ago <= 2 else "WEAK"
```

| Fuerza | Condición | Interpretación |
|--------|-----------|----------------|
| **STRONG** | Divergencia detectada en las últimas 2 barras | La divergencia es "fresca" — el mercado aún no la ha resuelto. Alta probabilidad de continuación/reversión según el tipo |
| **WEAK** | Divergencia tiene 3+ barras de antigüedad | La divergencia puede ya haber sido resuelta por el mercado. Menos confiable como señal aislada |

**Lógica detrás del umbral de 2 barras:** Una divergencia reciente (últimas 2 barras) tiene más relevancia porque el mercado aún no ha tenido tiempo de invalidarla. En timeframes cortos (5m), 2 barras = 10 minutos. En timeframes largos (4h), 2 barras = 8 horas. El umbral es el mismo número de barras, pero el horizonte temporal se adapta al timeframe.

**Limitación conocida:** El umbral de 2 barras es un punto de partida conservador, no un valor optimizado por backtest. Es candidato a parametrización en el Paso 6 (Análisis de Sensibilidad).

#### Cálculo de Dirección (Direction)

Compara el CVD actual vs el CVD de hace 2 barras:

```python
def get_direction(timeframe):
    bars = list(self._history[timeframe])[-3:]  # últimas 3 barras
    if len(bars) < 2:
        return "FLAT"

    if bars[-1]["cvd_value"] > bars[0]["cvd_value"] * 1.001:
        return "RISING"    # CVD subió > 0.1% en 2 barras
    elif bars[-1]["cvd_value"] < bars[0]["cvd_value"] * 0.999:
        return "FALLING"   # CVD bajó > 0.1% en 2 barras
    else:
        return "FLAT"      # cambio < 0.1%, sin tendencia clara
```

| Dirección | Umbral | Significado |
|-----------|--------|-------------|
| **RISING** | CVD actual > CVD_2barras × 1.001 | Flujo comprador dominante |
| **FALLING** | CVD actual < CVD_2barras × 0.999 | Flujo vendedor dominante |
| **FLAT** | Dentro del ±0.1% | Sin dirección clara |

#### Cálculo de Cambio Bar-to-Bar (`cvd_change_{tf}`)

```python
if len(hist) >= 2:
    change = hist[-1]["cvd_value"] - hist[-2]["cvd_value"]
```

Es la **diferencia entre el cierre de la última barra y la penúltima**. Representa cuánto se movió el flujo acumulado en la última barra completada.

#### Indicadores que Produce (6 × 5 timeframes = 30 indicadores)

| Indicador | Tipo | Timeframes | Descripción |
|-----------|------|------------|-------------|
| `cvd_{tf}` | float | 5m, 15m, 1h, 4h, 1D | Valor actual del CVD acumulado (positivo = comprador, negativo = vendedor) |
| `cvd_change_{tf}` | float | 5m, 15m, 1h, 4h, 1D | Cambio de CVD entre la última barra cerrada y la penúltima |
| `cvd_direction_{tf}` | str | 5m, 15m, 1h, 4h, 1D | Tendencia: "RISING", "FALLING" o "FLAT" |
| `cvd_divergence_{tf}` | str/None | 5m, 15m, 1h, 4h, 1D | Tipo de divergencia: "BULLISH", "BEARISH" o None |
| `cvd_divergence_{tf}_bars_ago` | int | 5m, 15m, 1h, 4h, 1D | Cuántas barras atrás se detectó la divergencia |
| `cvd_divergence_{tf}_strength` | str/None | 5m, 15m, 1h, 4h, 1D | Fuerza: "STRONG" (≤2 barras) o "WEAK" (>2 barras) |

#### Ejemplo Completo — Divergencia Bajista en 5m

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
  → cvd_divergence_5m_bars_ago = 1 (última barra)
  → cvd_divergence_5m_strength = "STRONG" (≤2 barras)

Indicadores completos de la barra:
  cvd_5m = +520.0                    (CVD actual)
  cvd_change_5m = +30.0              (última barra cerró +30 vs la anterior)
  cvd_direction_5m = "FALLING"       (520 < 510 × 1.001? No, pero 520 < 590 × 0.999 → FALLING desde barra 5)
  cvd_divergence_5m = "BEARISH"
  cvd_divergence_5m_bars_ago = 1
  cvd_divergence_5m_strength = "STRONG"
```

**Interpretación:** El CVD está divergiendo negativamente del precio. El precio está haciendo higher lows (más alto) pero el flujo de volumen está haciendo lower lows (menos volumen comprador). Esto advierte que la presión compradora está debilitándose aunque el precio suba — **señal bearish**. La divergencia es STRONG porque se detectó en la última barra (1 barra de antigüedad).

#### Ejemplo Completo — CVD Positivo sin Divergencia

```
Timestamp: 2026-03-26 10:15:00 UTC
Timeframe: 1h

  cvd_1h = +2,450.0          (flujo comprador neto fuerte)
  cvd_change_1h = +180.0     (última hora: +180 BTC de flujo comprador)
  cvd_direction_1h = "RISING"
  cvd_divergence_1h = None   (sin divergencia — precio y CVD suben juntos)
  cvd_divergence_1h_bars_ago = 0
  cvd_divergence_1h_strength = None
```

**Interpretación:** CVD positivo y subiendo con el precio = mercado sano, compradores dominantes. Sin divergencia = el movimiento tiene respaldo real de volumen. Operar a favor del flujo.

#### Cómo se Usa en el Motor de Señales

1. **Filtro de dirección:** `cvd_direction_5m = "RISING"` como condición opcional para estrategias long
2. **Divergencia como señal de alerta:** `cvd_divergence_15m = "BEARISH"` + `cvd_divergence_15m_strength = "STRONG"` = evitar longs o buscar shorts
3. **Contexto de flujo:** `cvd_4h > 0` = flujo comprador acumulado de la semana → sesgo alcista macro
4. **En YAML:** module "orderflow", indicator "cvd", timeframe "5m"/"15m"/"1h"/"4h"/"1D"

#### Dependencias y Uso Interno

- **MarketModeClassifier** usa `cvd_divergence_4h` para detectar transiciones de mercado (divergencia = posible cambio de régimen)
- **AI Analysis Engine** recolecta `cvd_1h`, `cvd_4h`, `cvd_direction_1h`, `cvd_divergence_1h`, `cvd_divergence_4h` para prompts de análisis macro
- **Frontend** muestra CVD table con: CVD, Delta, Cambio, Dirección (badge), Divergencia (badge con fuerza)

### 3.3 AbsorptionDetector — Detección de Absorción

**Archivo:** `backend/indicators/orderflow/absorption.py`

#### Concepto

La **absorción** ocurre cuando hay un flujo de volumen agresivo significativo pero el precio **no se mueve** en la dirección esperada. Esto indica que hay participantes grandes (generalmente institucionales) absorbiendo el volumen sin mover el precio:

```
Absorción Vendedora (bearish absorption):
  - Delta fuertemente positivo (mucha compra agresiva → buyers hitting the ask)
  - Pero el precio NO sube significativamente
  → Los compradores agresivos están siendo ABSORBIDOS por vendedores pasivos
  → Alguien grande está distribuyendo silenciosamente
  → Señal BEARISH (posible techo)

Absorción Compradora (bullish absorption):
  - Delta fuertemente negativo (mucha venta agresiva → sellers hitting the bid)
  - Pero el precio NO baja significativamente
  → Los vendedores agresivos están siendo ABSORBIDOS por compradores pasivos
  → Alguien grande está acumulando silenciosamente
  → Señal BULLISH (posible fondo)
```

#### Threshold — Algoritmo Percentil (v3)

**Historial de versiones del threshold:**

| Versión | Algoritmo | Problema |
|---------|-----------|---------|
| v1 | `max(avg × 1.5, total × 0.1)` | No adaptativo — falsos positivos en quieto, falsos negativos en volátil |
| v2 | Z-score ≥ 1.5 | Asume distribución normal. En BTC: stddev ≈ avg → threshold inalcanzable |
| **v3** | **Percentil ≥ 75** | **Rank-based, sin asunciones de distribución — funciona en cualquier régimen** |

**¿Por qué Z-score falló en la práctica?**

BTC tiene una distribución de delta **heavy-tailed** (cola larga). Con datos reales de 5m:
```
avg |delta| = 204 BTC,  stddev = 222 BTC  (stddev ≈ avg!)
→ Para z>=1.5: delta debe superar 204 + 1.5×222 = 537 BTC
→ Solo el 0.5% de barras lo logran → el indicador nunca dispara
```

El Z-score falla porque asume distribución normal (campana de Gauss), pero el delta de BTC tiene una distribución asimétrica con spikes extremos que inflan el stddev.

**Solución v3 — Percentil Rank-Based:**

```python
def _percentile_rank(value: float, history: list[float]) -> float:
    """Cuenta qué porcentaje del historial es menor al valor actual."""
    count_below = sum(1 for h in history if h < value)
    return count_below / len(history) * 100.0

# Absorción: delta en el cuartil superior del historial
abs_deltas = [abs(b["delta"]) for b in hist[-20:]]
percentile = _percentile_rank(abs(delta), abs_deltas)

absorption_sell = (percentile >= 75) and (delta > 0) and (abs(price_change_pct) <= max_price_pct)
absorption_buy  = (percentile >= 75) and (delta < 0) and (abs(price_change_pct) <= max_price_pct)
```

**Nota (banda simétrica):** el chequeo de precio es una banda simétrica —
`abs(price_change_pct) <= max_price_pct` — no un tope de un solo lado. Absorción
requiere que el precio se mantenga FLAT (dentro de la tolerancia) en cualquier
dirección; un movimiento grande en contra (ej. -2% con fuerte delta comprador)
ya NO se considera absorción, sino ruptura/blow-off activo (fix del audit
forense Track B, jul-2026).

**¿Por qué percentil es superior para este caso?**

| Propiedad | Z-score | Percentil |
|-----------|---------|-----------|
| Asume distribución normal | ✅ Sí (problema con BTC) | ❌ No — rank-based |
| Robusto contra outliers | ❌ Un spike infla stddev | ✅ Un outlier no afecta el resto |
| Adaptativo a volatilidad alta | ❌ Threshold se vuelve inalcanzable | ✅ Siempre el top 25% |
| Adaptativo a volatilidad baja | ✅ Sí | ✅ Siempre el top 25% |
| Frecuencia de detección | Variable (puede ser 0%) | Estable (~25% candidatos) |

**Umbrales:**

| Constant | Valor | Significado |
|----------|-------|-------------|
| `ABSORPTION_PERCENTILE_MIN` | 75 | Top 25% del historial → señal básica |
| `ABSORPTION_PERCENTILE_STRONG` | 90 | Top 10% del historial → señal fuerte |

**Adaptación a cualquier régimen de mercado:**

| Régimen | avg |delta| | Para P75 se necesita | ¿Alcanzable? |
|---------|------------|---------------------|-------------|
| Mercado quieto | 5 BTC | ~8 BTC | ✅ Siempre el top 25% |
| Mercado normal | 50 BTC | ~75 BTC | ✅ Siempre el top 25% |
| Mercado volátil | 200 BTC | ~280 BTC | ✅ Siempre el top 25% |
| Mercado extremo | 500 BTC | ~700 BTC | ✅ Siempre el top 25% |

**Indicador en frontend:** La columna `Pct` muestra el percentil de la última barra:
- `P90+` 🔴 — señal fuerte, top 10%
- `P75-P89` 🟡 — señal básica, top 25%
- `P50-P74` ⚪ — mitad superior, normal
- `< P50` ⬛ — sin interés

#### Tolerancia de Precio por Timeframe

El precio NO tiene que quedarse exactamente igual — se permite un movimiento proporcional al horizonte del timeframe. La tolerancia está **calibrada contra el movimiento promedio real de BTCUSDT** por timeframe:

| Timeframe | Tolerancia máxima | Mov. promedio típico | Ejemplo a $70,000 | Lógica |
|-----------|-------------------|---------------------|-------------------|--------|
| 5m | ±0.08% | ±0.04% | ±$56 | 2× el promedio del TF |
| 15m | ±0.12% | ±0.08% | ±$84 | ~1.5× el promedio |
| 1h | ±0.20% | ±0.18% | ±$140 | ~1× el promedio |
| 4h | ±0.40% | ±0.45% | ±$280 | ~1× el promedio |
| 1D | ±0.80% | ±1.20% | ±$560 | ~0.7× el promedio |

**Lógica de calibración:** La absorción ocurre cuando el precio se mueve **menos** de lo esperado para ese timeframe, dado el volumen agresivo que llegó.

**Frecuencia esperada de detección:** Con percentil ≥ 75 y tolerancia calibrada, ~10-15% de las barras presentan absorción confirmada — frecuencia realista y consistente en cualquier régimen de mercado.

#### Lookback Unificado

El historial de barras usa el mismo mapa que Delta y CVD para consistencia de horizonte:

| Timeframe | Barras almacenadas | Horizonte |
|-----------|-------------------|-----------|
| 5m | 96 barras | ≈ 8 horas |
| 15m | 64 barras | ≈ 16 horas |
| 1h | 24 barras | ≈ 1 día |
| 4h | 42 barras | ≈ 7 días |
| 1D | 30 barras | ≈ 1 mes |

El percentil se calcula sobre las últimas 20 barras del historial (dentro del deque del TF).

#### Cluster de Absorción

Un **cluster** es cuando hay ≥2 barras **consecutivas** de absorción desde la barra más reciente. No es suficiente tener 2 absorciones dispersas en una ventana — deben ser una racha ininterrumpida. Esto distingue acumulación/distribución institucional activa de eventos aislados sin relación.

**Por qué exige consecutividad:**
- Una absorción en barra 1 y otra en barra 4 (con 2 barras normales en medio) pueden ser eventos completamente independientes
- Dos absorciones consecutivas indican que el mismo participante grande está construyendo posición activamente
- Tres o más = alta confianza de actividad institucional sostenida

**Lookback por timeframe** (proporcional al horizonte, no hardcoded):

| Timeframe | Lookback del cluster | Horizonte |
|-----------|---------------------|-----------|
| 5m | 5 barras | 25 min |
| 15m | 5 barras | 75 min |
| 1h | 3 barras | 3 horas |
| 4h | 3 barras | 12 horas |
| 1D | 3 barras | 3 días |

**Strength relativo al percentil:** La fuerza del cluster ya no se mide por el delta promedio, sino por el **percentil promedio (0-100)** de las barras del cluster. Esto indica cuánto superó cada barra el umbral de significancia:

| Percentil promedio | Fuerza | Interpretación |
|---------------------|--------|----------------|
| ≥ 90 | Muy fuerte | Absorción extrema (top 10%), alta confianza |
| 75 - 89 | Fuerte | Absorción significativa (top 25%) |
| < 75 | Débil | No debería ocurrir (umbral mínimo de entrada al cluster es P75) |

```python
def detect_cluster(self, timeframe: str) -> dict:
    lookback = ABSORPTION_CLUSTER_LOOKBACK.get(timeframe, 5)
    hist = list(self._history[timeframe])[-lookback:]

    # Contar racha consecutiva desde la barra más reciente
    buy_streak = 0
    for bar in reversed(hist):
        if bar.get("absorption_buy"):
            buy_streak += 1
        else:
            break

    sell_streak = 0
    for bar in reversed(hist):
        if bar.get("absorption_sell"):
            sell_streak += 1
        else:
            break

    # Cluster = racha consecutiva ≥ 2
    buy_cluster = buy_streak >= 2
    sell_cluster = sell_streak >= 2

    # Strength = percentil promedio (0-100) de las barras del cluster
    buy_pcts = [b.get("percentile", 0) for b in reversed(hist)[:buy_streak] if b.get("percentile")]
    sell_pcts = [b.get("percentile", 0) for b in reversed(hist)[:sell_streak] if b.get("percentile")]
    buy_strength = sum(buy_pcts) / len(buy_pcts) if buy_pcts else 0.0
    sell_strength = sum(sell_pcts) / len(sell_pcts) if sell_pcts else 0.0

    return {
        "buy_cluster": buy_cluster,     # bool: racha ≥ 2
        "sell_cluster": sell_cluster,    # bool: racha ≥ 2
        "buy_streak": buy_streak,        # int: barras consecutivas
        "sell_streak": sell_streak,      # int: barras consecutivas
        "buy_count": total_buy_in_lookback,
        "sell_count": total_sell_in_lookback,
        "buy_strength": round(buy_strength, 1),   # percentil promedio (0-100)
        "sell_strength": round(sell_strength, 1),
    }
```

#### Indicadores que Produce (12 por TF = 60 totales)

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `absorption_buy_{tf}` | bool | Absorción compradora en la última barra cerrada |
| `absorption_sell_{tf}` | bool | Absorción vendedora en la última barra cerrada |
| `absorption_buy_cluster_{tf}` | bool | ≥2 absorciones compradoras **consecutivas** (señal P1) |
| `absorption_sell_cluster_{tf}` | bool | ≥2 absorciones vendedoras **consecutivas** (señal P1) |
| `absorption_buy_streak_{tf}` | int | Rachas consecutivas de absorción compradora desde la barra actual |
| `absorption_sell_streak_{tf}` | int | Rachas consecutivas de absorción vendedora desde la barra actual |
| `absorption_buy_count_{tf}` | int | Conteo total de absorciones compradoras en lookback |
| `absorption_sell_count_{tf}` | int | Conteo total de absorciones vendedoras en lookback |
| `absorption_buy_strength_{tf}` | float | Percentil promedio (0-100) del cluster comprador |
| `absorption_sell_strength_{tf}` | float | Percentil promedio (0-100) del cluster vendedor |
| `absorption_percentile_{tf}` | float | Percentil rank del |delta| de la última barra (0-100). ≥75 = absorción activa |
| `absorption_avg_delta_{tf}` | float | Delta absoluto promedio del lookback (referencia/debug) |

El método `get_current_absorption()` puede calcular indicadores "live" (barra en
curso sin cerrar) — `absorption_buy_live_{tf}` / `absorption_sell_live_{tf}` —
pero **NO está wireado en el motor Nautilus**: `AbsorptionActor` solo publica
`get_all_indicators()` (barras cerradas). Las claves `_live_{tf}` existen en el
código pero hoy son dead code en el path canónico — no confiar en su presencia
en el registry hasta que se conecte explícitamente. (El motor Legacy SÍ las
publica vía `backend/indicators/orderflow/module.py`; la asimetría legacy↔Nautilus
es deuda de portado, no de este fix.)

#### Ejemplo Completo — Absorción Vendedora en 4H

```
Timestamp: 2026-03-26 14:35:00 UTC
Timeframe: 4H

Historial (últimas 20 barras 4H, |delta| ordenado):
  valores: [12, 18, 22, 28, 35, 38, 42, 45, 48, 52,
            55, 60, 62, 68, 72, 78, 85, 89, 95, 110]
  avg_abs_delta = 55.2 BTC

Barra 4H actual (en curso):
  delta = +95.0 BTC          ← Fuerte presión compradora
  total = 620.0 BTC
  price_change_pct = +0.03%  ← Precio casi no se mueve

Cálculo percentil:
  |delta| = 95.0 BTC
  Valores del historial menores a 95.0: 18 de 20 barras
  percentile = 18/20 × 100 = 90.0 ≥ 75 ✅  (top 10% — señal fuerte)
  delta > 0 ✅
  price_change_pct (+0.03%) ≤ tolerancia 4H (0.40%) ✅

  → ABSORCIÓN VENDEDORA detectada!
  → absorption_sell_4h = True
  → absorption_percentile_4h = 90.0

Barras anteriores (últimas 3 — lookback cluster 4H):
  Barra 1: delta=+89.2, pct_rank=85%, price=+0.02% → absorción ✅
  Barra 2: delta=+12.3, pct_rank=15%, price=+0.05% → NO absorción (pct < 75)
  Barra 3: delta=+95.1, pct_rank=91%, price=-0.01% → absorción ✅

Cluster detection (lookback=3):
  sell_streak: desde barra más reciente: barra3=✅, barra2=❌ → streak=1
  → streak < 2 → absorption_sell_cluster_4h = False (no hay racha consecutiva)
  → sell_count = 2 (total en lookback)
```

**Nota sobre cluster:** El cluster exige barras **consecutivas**. Aunque hay 2 absorciones en el lookback, están separadas por una barra sin absorción → no forma cluster. Cuando lleguen 2 barras consecutivas con absorción → `sell_cluster = True`.

#### Ejemplo Comparativo — Percentil vs Z-score vs Threshold Antiguo

```
Escenario: BTC mercado volátil, 5m
  Historial (20 barras): avg=204 BTC, stddev=222 BTC
  Barra actual: delta=+250 BTC, precio sube +0.05%

Versión antigua (v1 — threshold fijo):
  threshold = max(204 × 1.5, 1060 × 0.1) = max(306, 106) = 306
  250 > 306 ❌ → NO detecta (threshold demasiado alto)

Versión Z-score (v2 — falló con BTC):
  z = (250 - 204) / 222 = 0.21 < 1.5 ❌ → NO detecta
  (stddev enorme por distribución heavy-tailed de BTC)

Versión Percentil (v3 — actual):
  Valores historial: 14 de 20 barras tienen |delta| < 250 BTC
  percentile = 14/20 × 100 = 70 < 75 ❌ → NO detecta
  (correcto — +250 BTC no es inusual en este régimen)

Escenario 2: misma sesión, barra con delta=+580 BTC:
  Valores historial: 19 de 20 barras tienen |delta| < 580 BTC
  percentile = 19/20 × 100 = 95 ≥ 75 ✅ (top 5% — sí es inusual)
  precio sube +0.04% ≤ tolerancia 5m (0.08%) ✅
  → DETECTA absorción vendedora ✓ — adaptativo al régimen
```

#### Cómo se Usa en el Motor de Señales

1. **Señal directa:** `absorption_sell_cluster_4h = True` → señal P1 alcista (vendedores siendo absorbidos)
2. **Filtro de contexto:** `absorption_buy_15m = True` → evitar shorts en esa zona
3. **En YAML:**
```yaml
optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "absorption_sell_cluster"
      timeframe: "15m"
      operator: "=="
      value: true
      description: "Cluster de absorción vendedora (P1 alcista)"
```

### 3.4 ImbalanceCalculator — Imbalances en Footprint

**Archivo:** `backend/indicators/orderflow/imbalance.py`

#### Concepto

Un **imbalance de footprint** es cuando en un nivel de precio específico, hay significativamente más volumen agresivo de un lado que del otro. Revela dónde están los participantes grandes posicionándose agresivamente:

```
Imbalance Comprador (buy zone):
  buy_volume / sell_volume ≥ 3:1
  → Los compradores agresivos dominan ese nivel de $10
  → Zona de soporte potencial / acumulación activa

Imbalance Vendedor (sell zone):
  sell_volume / buy_volume ≥ 3:1
  → Los vendedores agresivos dominan ese nivel de $10
  → Zona de resistencia potencial / distribución activa
```

El footprint se construye agrupando todos los trades de una barra en buckets de **$10** (TICK_SIZE). Cada bucket acumula el volumen comprador (takers que hit el ask) y vendedor (takers que hit el bid) separadamente.

#### Timeframes y Horizonte de Datos

El ImbalanceCalculator funciona en **5 timeframes simultáneos**. El historial se almacena con el mapa unificado de RTB-Flow:

| Timeframe | Barras almacenadas | Horizonte | Rol |
|-----------|-------------------|-----------|-----|
| 5m | 96 barras | ≈ 8 horas | Scalping (sesión completa) |
| 15m | 64 barras | ≈ 16 horas | Intradía (día completo) |
| 1h | 24 barras | ≈ 1 día | Intradía-L (día operativo) |
| 4h | 42 barras | ≈ 7 días | Contexto (semana completa) |
| 1D | 30 barras | ≈ 1 mes | Macro (mes completo) |

**¿Se resetea el historial?** No directamente. El `_history` es un `deque` de barras cerradas — al llenarse, descarta la más antigua (FIFO). El `_footprint` (barra en curso) se resetea a 0 en cada cierre de período.

**¿Hay seed histórico desde klines?** No — las klines de Binance solo proveen OHLCV total, no la distribución por nivel de $10. El imbalance requiere datos tick-by-tick. En Nautilus, el seed histórico soportado es **solo desde aggTrades** (`--imbalance-warmup-days`, opt-in), aplicando el límite estricto `timestamp < replay_start_ms`; si no se habilita, el historial se construye orgánicamente desde el arranque/replay.

#### Parámetros

```python
TICK_SIZE = 10.0           # Agrupación de $10 por nivel de precio
IMBALANCE_RATIO = 3.0      # Mínimo 3:1 para considerar imbalance significativo
MIN_VOL_THRESHOLD = 0.001  # BTC mínimo en un nivel para considerar (filtra ruido)
STACKED_MIN_COUNT = 3      # ≥3 niveles adyacentes para stacked
DOMINANT_RATIO = 1.5       # Un lado supera al otro en ≥50% para dominance
```

#### Tipos de Imbalance

**1. Imbalance Simple**
Un nivel de $10 con ratio ≥ 3:1. El caso base.

**2. Stacked Imbalance**
≥3 imbalances del mismo tipo en niveles adyacentes (consecutivos de $10). Señal institucional de alta confianza:

```
$70,530: buy/sell = 4.5:1 → BUY imbalance
$70,520: buy/sell = 3.8:1 → BUY imbalance
$70,510: buy/sell = 3.1:1 → BUY imbalance
↑ 3 niveles consecutivos → STACKED BUY → zona de acumulación significativa
```

La detección de stacked usa un algoritmo de racha máxima — busca la racha más larga de imbalances adyacentes (gap máximo = $10). El stacked buy/sell indica que institucionales construyeron posición en una banda de precio específica — esa zona tiende a actuar como soporte/resistencia en el futuro próximo.

**3. Diagonal Imbalance**
Compara el buy_vol de un nivel con el sell_vol del nivel adyacente superior. Detecta presión direccional diagonal típica de momentum agresivo:

```
Diagonal Buy:  buy[nivel_n] / sell[nivel_n+1] ≥ 3:1
→ Compradores en n están "persiguiendo" el precio hacia n+1

Diagonal Sell: sell[nivel_n] / buy[nivel_n-1] ≥ 3:1
→ Vendedores en n están "persiguiendo" el precio hacia n-1
```

#### Dominance y Tendencia

**Dominance:** Compara el total de buy zones vs sell zones:
- `BUY`: buy zones > sell zones × 1.5
- `SELL`: sell zones > buy zones × 1.5
- `NEUTRAL`: balance entre ambos lados

**Tendencia histórica (`imbalance_trend_{tf}`):** Analiza las últimas 3 barras del historial:

| Valor | Condición | Interpretación |
|-------|-----------|----------------|
| `BUY_PERSISTING` | 3/3 barras = BUY dominant | Presión compradora sostenida — momentum alcista |
| `SELL_PERSISTING` | 3/3 barras = SELL dominant | Presión vendedora sostenida — momentum bajista |
| `SHIFTING_BULL` | Última barra = BUY, anterior ≠ BUY | Cambio de sesgo hacia compra |
| `SHIFTING_BEAR` | Última barra = SELL, anterior ≠ SELL | Cambio de sesgo hacia venta |
| `NEUTRAL` | Sin patrón claro | Sin dirección institucional definida |

#### Percentiles Históricos

El conteo de imbalances por barra se relativiza contra el historial del TF:

```python
buy_percentile = _percentile_rank(cur_buy_count, historical_buy_counts)
```

Un `imbalance_buy_percentile_5m = P90` significa que la barra actual tiene más buy zones que el 90% de las barras anteriores en 5m — evento inusual, posible acumulación significativa.

#### Indicadores que Produce (17 por TF = 85 totales)

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `imbalance_buy_count_{tf}` | int | Número de buy zones en la última barra |
| `imbalance_sell_count_{tf}` | int | Número de sell zones en la última barra |
| `imbalance_buy_percentile_{tf}` | float/None | Percentil del buy count vs historial (0-100) |
| `imbalance_sell_percentile_{tf}` | float/None | Percentil del sell count vs historial (0-100) |
| `imbalance_buy_zones_{tf}` | list | Lista de buy zones: [{price, ratio, buy_vol, sell_vol}] |
| `imbalance_sell_zones_{tf}` | list | Lista de sell zones: [{price, ratio, buy_vol, sell_vol}] |
| `imbalance_stacked_buy_{tf}` | bool | ≥3 buy imbalances consecutivos |
| `imbalance_stacked_sell_{tf}` | bool | ≥3 sell imbalances consecutivos |
| `imbalance_stacked_buy_count_{tf}` | int | Longitud de la racha stacked buy (máxima) |
| `imbalance_stacked_sell_count_{tf}` | int | Longitud de la racha stacked sell (máxima) |
| `imbalance_stacked_buy_zone_{tf}` | list/None | [precio_bajo, precio_alto] de la zona stacked buy |
| `imbalance_stacked_sell_zone_{tf}` | list/None | [precio_bajo, precio_alto] de la zona stacked sell |
| `imbalance_dominant_{tf}` | str | "BUY" / "SELL" / "NEUTRAL" |
| `imbalance_diagonal_buy_{tf}` | int | Conteo de imbalances diagonales compradores |
| `imbalance_diagonal_sell_{tf}` | int | Conteo de imbalances diagonales vendedores |
| `imbalance_trend_{tf}` | str | Tendencia del dominance en últimas 3 barras |

Live indicators (barra en curso, sin cerrar):
- `imbalance_stacked_buy_live_{tf}`, `imbalance_stacked_sell_live_{tf}`
- `imbalance_dominant_live_{tf}`, `imbalance_diagonal_buy_live_{tf}`, `imbalance_diagonal_sell_live_{tf}`

#### Tabla Frontend — IMBALANCE

La tabla IMBALANCE muestra 7 columnas por timeframe:

| Columna | Descripción | Colores |
|---------|-------------|---------|
| **TF** | Timeframe | 🟢🩵🔵🟣🟠 por rol |
| **B Cnt** | Buy zones count + percentile | Verde, P90+ rojo, P75+ amarillo |
| **S Cnt** | Sell zones count + percentile | Rojo, P90+ rojo, P75+ amarillo |
| **Stacked** | ▲ STK / ▼ STK / B+S | Verde/Rojo/Amarillo |
| **Dominant** | BUY / SELL / NEUTRAL | Verde/Rojo/Gris |
| **Tendencia** | ▲▲ BUY / ▼▼ SELL / ↑ BULL / ↓ BEAR | Gradiente de color |
| **Diag** | ↗N/↘N (buy/sell diagonales) | Verde/Rojo |

Sub-fila: cuando hay stacked, muestra la zona de precio (ej: ↑ 4× $70,500 – $70,530).

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Timeframe: 5m
Footprint de la barra (buckets de $10):

  Nivel $70,530: buy=45.2, sell=12.3 → ratio 3.67 → BUY imbalance ✅
  Nivel $70,520: buy=23.1, sell= 8.9 → ratio 2.60 → No imbalance
  Nivel $70,510: buy=67.8, sell=15.4 → ratio 4.40 → BUY imbalance ✅
  Nivel $70,500: buy=89.3, sell=18.2 → ratio 4.91 → BUY imbalance ✅
  Nivel $70,490: buy=34.5, sell=12.1 → ratio 2.85 → No imbalance
  Nivel $70,480: buy=12.3, sell=45.8 → ratio 3.73 → SELL imbalance ✅

Imbalances detectados:
  buy_zones = [{$70,530, ratio:3.67}, {$70,510, ratio:4.40}, {$70,500, ratio:4.91}]
  sell_zones = [{$70,480, ratio:3.73}]
  buy_count = 3, sell_count = 1

Stacked detection (buy_zones ordenadas por precio):
  $70,500 → $70,510 → $70,530 (gap de $20 entre 510 y 530 → NO son adyacentes de $10)
  → Solo $70,500 y $70,510 son adyacentes → racha = 2 < 3 → stacked_buy = False

Diagonal detection:
  $70,500 (buy=89.3) vs $70,510 (sell=15.4) → 89.3/15.4 = 5.8 ≥ 3.0 → diagonal_buy ✅

Dominance:
  3 buy zones vs 1 sell zone → 3 > 1 × 1.5 → dominant = "BUY"

Indicadores:
  imbalance_buy_count_5m = 3
  imbalance_sell_count_5m = 1
  imbalance_stacked_buy_5m = False  (solo 2 adyacentes)
  imbalance_stacked_sell_5m = False
  imbalance_dominant_5m = "BUY"
  imbalance_diagonal_buy_5m = 1
  imbalance_diagonal_sell_5m = 0
  imbalance_trend_5m = (depende de barras anteriores)
```

#### Cómo se Usa en el Motor de Señales

```yaml
# Filtro: stacked buy en 5m como confirmación de soporte
optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "imbalance_stacked_buy"
      timeframe: "5m"
      operator: "=="
      value: true
      description: "Stacked buy imbalance (zona de soporte activa)"

# Filtro: dominant BUY en 15m como sesgo direccional
    - module: "orderflow"
      indicator: "imbalance_dominant"
      timeframe: "15m"
      operator: "=="
      value: "BUY"
      description: "Dominance comprador en 15m"
```

**Señales de alta confianza:**
- `stacked_buy + BUY_PERSISTING` → zona de acumulación institucional sostenida → buscar longs
- `stacked_sell + SELL_PERSISTING` → zona de distribución institucional sostenida → buscar shorts
- `diagonal_buy alto + dominant=BUY` → momentum comprador agresivo → scalp long
- `buy_percentile P90+ + dominant=SELL` → paradoja → posible trampa alcista (distribución disfrazada)

### 3.5 AggressiveOrderTracker — Tracking de Ballenas

**Archivo:** `backend/indicators/orderflow/aggressive.py`

#### Concepto

El `AggressiveOrderTracker` rastrea órdenes grandes (≥0.01 BTC) y especialmente whales (≥0.1 BTC) que agreden el libro. El tamaño de la orden indica el tipo de participante:

| Tipo | Tamaño | Participante probable |
|------|--------|----------------------|
| Large | ≥0.01 BTC | Trader avanzado / mini-whale |
| Whale | ≥0.1 BTC | Institucional / smart money |

El tracker opera en tiempo real sobre el stream `aggTrade` de Binance. **No tiene timeframes fijos** como Delta o CVD — funciona con ventanas rolling de tiempo (5m, 15m, 1h) calculadas dinámicamente.

#### Almacenamiento y Horizonte de Datos

**Órdenes individuales:**
- `_orders`: `deque(maxlen=5000)` — últimas 5000 órdenes ≥0.01 BTC
- `_recent`: `deque(maxlen=100)` — últimas 100 para broadcast al frontend
- Sin reset diario — ventanas rolling filtran por timestamp

> **Nota — 5000 vs `MAX_AGGRESSIVE_ORDERS`:** los conteos globales (sin ventana) del indicador —
> `aggressive_whale_buy_count`, `aggressive_large_*_count`, `aggressive_whale_ratio`/`dominance` — se
> calculan sobre hasta 5000 órdenes por lado (`_orders`, `_whale_buy`, `_whale_sell`, recortados por
> `_trim_old`/`_trim_whale_buy`/`_trim_whale_sell` con `max_keep=5000`). Este 5000 es intencional y
> **distinto** de `MAX_AGGRESSIVE_ORDERS = 500` en `backend/config.py`, que pertenece a la clase legacy
> separada `backend/engine/aggressive_orders.py` (no a este indicador). No confundir ambos valores.

**Historial de snapshots para percentiles:**

Al cierre de cada barra de 5m, 15m y 1h, el sistema guarda un snapshot del estado de la ventana rolling correspondiente. Este historial es la base para calcular percentiles:

| Ventana | Barras guardadas | Horizonte | Cuándo se guarda |
|---------|-----------------|-----------|-----------------|
| 5m | 96 snapshots | ≈ 8 horas | Al cierre de cada vela 5m |
| 15m | 64 snapshots | ≈ 16 horas | Al cierre de cada vela 15m |
| 1h | 24 snapshots | ≈ 1 día | Al cierre de cada vela 1h |

**¿Se resetea?** Los snapshots no se resetean — el `deque` descarta los más antiguos automáticamente (FIFO). Las ventanas rolling se calculan siempre desde el timestamp actual hacia atrás.

#### Burst Detection

Un **burst** es cuando ≥5 órdenes de whale aparecen en la misma dirección en menos de 60 segundos. Es la señal de actividad institucional más urgente del tracker:

```python
BURST_WINDOW = 60   # segundos de ventana deslizante
BURST_MIN_COUNT = 5 # mínimo de whales para confirmar burst

# Lógica:
whales_buy_últimos_60s ≥ 5  → burst_detected=True, direction="BUY"
whales_sell_últimos_60s ≥ 5 → burst_detected=True, direction="SELL"
```

#### Análisis de Percentiles — Sistema de Contexto Histórico

La principal limitación del tracking de órdenes agresivas sin contexto es: **si hay 8 whales en 5m, ¿es mucho o poco?** Depende del mercado actual. En un mercado volátil, 8 whales puede ser normal. En un mercado quieto, puede ser un evento extremo.

**Solución: percentil rank-based sobre historial de snapshots.**

Para cada ventana (5m, 15m, 1h) se calcula el percentil de la actividad actual vs el historial de snapshots:

```python
# Ejemplo para ventana 5m:
whale_buy_pct = _percentile_rank(
    value=current_whale_buy_count,    # whales buy en la última barra de 5m
    history=[snap["whale_buy"] for snap in hist_5m]  # historial de 96 barras
)
```

**Clasificación de actividad:**

| Percentil | Label | Interpretación trading |
|-----------|-------|----------------------|
| ≥ P95 | `EXTREME` 🔴 | Evento excepcional — probable noticias macro, squeeze o manipulación |
| ≥ P80 | `HIGH` 🟡 | Actividad institucional elevada — prestar atención máxima |
| ≥ P60 | `ABOVE_AVG` 🩵 | Por encima del promedio — sesgo institucional presente |
| ≥ P40 | `NORMAL` ⚪ | Rango normal del mercado — operar con normalidad |
| < P40 | `LOW` ⬛ | Mercado en calma — esperar o reducir tamaño |

**Métricas de percentil calculadas por ventana:**

| Métrica | Descripción |
|---------|-------------|
| `whale_buy_pct` | Percentil del conteo de whale buys vs historial |
| `whale_sell_pct` | Percentil del conteo de whale sells vs historial |
| `total_whale_pct` | Percentil del total de whales (ambos lados) — el más importante |
| `total_large_pct` | Percentil del total de larges (≥0.01 BTC) |
| `vol_buy_pct` | Percentil del volumen whale comprador |
| `vol_sell_pct` | Percentil del volumen whale vendedor |
| `regime` | Clasificación: EXTREME/HIGH/ABOVE_AVG/NORMAL/LOW |
| `dominant` | Sesgo direccional: BUY/SELL/NEUTRAL (basado en volumen whale) |

#### Indicadores que Produce

**Globales (desde el inicio, sin ventana):**

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `aggressive_whale_buy_count` | int | Total whale buys sobre hasta 5000 órdenes por lado (deque `maxlen=5000`) |
| `aggressive_whale_sell_count` | int | Total whale sells |
| `aggressive_whale_buy_volume` | float | Volumen total whale buy (BTC) |
| `aggressive_whale_sell_volume` | float | Volumen total whale sell (BTC) |
| `aggressive_large_buy_count` | int | Total large buys |
| `aggressive_large_sell_count` | int | Total large sells |
| `aggressive_whale_ratio` | float | buy_vol / sell_vol de whales |
| `aggressive_whale_dominance` | str | "BUY" / "SELL" / "NEUTRAL" |
| `aggressive_burst_detected` | bool | Burst activo en últimos 60s |
| `aggressive_burst_direction` | str/None | "BUY" / "SELL" |

**Ventanas Rolling:**

| Indicador | Descripción |
|-----------|-------------|
| `aggressive_rolling_5m` | Dict con buy_count, sell_count, buy_vol, sell_vol en los últimos 5min |
| `aggressive_rolling_15m` | Ídem para últimos 15min |
| `aggressive_rolling_1h` | Ídem para última hora |

**Percentiles por ventana:**

| Indicador | Descripción |
|-----------|-------------|
| `aggressive_percentile_5m` | Dict con métricas de percentil para ventana 5m |
| `aggressive_percentile_15m` | Dict con métricas de percentil para ventana 15m |
| `aggressive_percentile_1h` | Dict con métricas de percentil para ventana 1h |

Estructura de cada dict percentil:
```python
{
    "whale_buy_pct":   75.0,      # percentil del whale buy count
    "whale_sell_pct":  20.0,      # percentil del whale sell count
    "total_whale_pct": 55.0,      # percentil del total de whales
    "total_large_pct": 60.0,      # percentil del total de larges
    "vol_buy_pct":     80.0,      # percentil del volumen whale buy
    "vol_sell_pct":    15.0,      # percentil del volumen whale sell
    "regime":          "ABOVE_AVG",  # clasificación
    "dominant":        "BUY",     # sesgo direccional
    "bars_history":    64,        # barras de historial disponibles
    "whale_buy_now":   6,         # conteo actual (para referencia)
    "whale_sell_now":  2,
    "whale_vol_buy":   3.45,      # volumen actual (BTC)
    "whale_vol_sell":  0.85,
}
```

#### Panel Frontend — ACTIVIDAD WHALE / PERCENTILES

Al pie de la tabla de ÓRDENES AGRESIVAS, se muestra un panel con 3 filas (5m, 15m, 1h):

| Columna | Descripción | Colores |
|---------|-------------|---------|
| **VNT** | Ventana temporal | Gris |
| **🐳 B** | Percentil whale buy | P95+ rojo, P80+ amarillo, P60+ cyan |
| **🐳 S** | Percentil whale sell | P95+ rojo, P80+ amarillo, P60+ cyan |
| **TOT** | Percentil total whales (principal) | P95+ rojo, P80+ amarillo, P60+ cyan |
| **Régimen** | EXTREMO/ALTO/SOBRE AVG/NORMAL/BAJO | Con badge de color |
| **Sesgo** | BUY ▲ / SELL ▼ / NEUTRO | Verde/Rojo/Gris |

Sub-fila de detalle: muestra conteo y volumen de whales actuales (cuando > 0).

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC

Ventana 5m — actividad actual:
  whale_buy_count: 9, whale_sell_count: 1
  whale_vol_buy: 2.56 BTC, whale_vol_sell: 0.22 BTC

Historial 5m (últimas 96 barras):
  avg whale_buy por barra: 2.1
  avg whale_sell por barra: 1.8
  avg total_whale por barra: 3.9

Cálculo percentiles:
  whale_buy_pct  = _percentile_rank(9, historial_buy)  = P93   (9 es más que el 93% de las barras)
  whale_sell_pct = _percentile_rank(1, historial_sell) = P22
  total_whale_pct = _percentile_rank(10, hist_total)   = P96  ← top 4%!
  vol_buy_pct    = _percentile_rank(2.56, hist_vol_buy) = P91

  regime   = "EXTREME" (P96 ≥ P95)
  dominant = "BUY" (vol_buy 2.56 >> vol_sell 0.22 × 1.3)

Burst check:
  9 whale buys en la ventana de 60s → 5 de ellos en 36s
  burst_detected = True, direction = "BUY"

Frontend muestra:
  5m | 🐳B P93 | 🐳S P22 | TOT P96 | [EXTREMO] | BUY ▲
  Sub: 5m → 🐳9 (2.6 BTC) 🐳1 (0.2 BTC)
```

**Interpretación:** En los últimos 5 minutos hubo 9 whale buys vs 1 whale sell — actividad en P96, es decir, solo el 4% de las barras de las últimas 8 horas tuvieron tanta actividad whale. Combinado con burst activo y dominancia compradora masiva → señal institucional bullish de muy alta confianza.

#### Cómo se Usa en el Motor de Señales

```yaml
# Filtro: actividad whale extrema como confirmación de momentum
optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "aggressive_burst_detected"
      operator: "=="
      value: true
      description: "Burst de whale activo"

# Usando percentiles (acceso futuro cuando YAML soporte nested keys):
# aggressive_percentile_5m.total_whale_pct >= 80
```

**Señales de alta confianza:**
- `burst_detected=True + direction=BUY + regime=EXTREME` → entrada institucional masiva → scalp long inmediato
- `total_whale_pct P95+ 5m + dominant=BUY` → acumulación inusual en sesión → sesgo alcista para intradía
- `vol_sell_pct P95+ + burst=SELL` → distribución masiva → evitar longs, buscar shorts
- `total_whale_pct < P40 en las 3 ventanas` → mercado en calma institucional → reducir tamaño, esperar setup

### 3.6 SweepDetector — Barridas de Liquidity

**Archivo:** `backend/indicators/orderflow/sweep.py`

#### Concepto

Un **sweep** (barrida de liquidez) es un movimiento rápido del precio que atraviesa múltiples niveles del orderbook en menos de 100ms, "barriendo" las órdenes pasivas acumuladas. Es una de las señales más poderosas en Order Flow porque revela:

- **Dónde estaba la liquidez** → los niveles barridos eran soporte/resistencia
- **Quién está en control** → el lado que ejecuta el sweep (buy sweep = compradores agresivos, sell sweep = vendedores agresivos)
- **Si el mercado confirma o rechaza** → un sweep seguido de reversa = false breakout (trampa); seguido de continuación = momentum real

```
Sweep de Compra (Buy Sweep):
  BUY trade → $70,490
  BUY trade → $70,495  ← precio sube progresivamente
  BUY trade → $70,502
  BUY trade → $70,510
  BUY trade → $70,520   } en < 100ms, vol total = 0.84 BTC
  ↑ Se barrieron stops y órdenes limit de venta en la zona $70,490-$70,520

Sweep de Venta (Sell Sweep):
  SELL trade → $70,520
  SELL trade → $70,510  ← precio baja progresivamente
  SELL trade → $70,502
  SELL trade → $70,490  } en < 100ms
  ↑ Se barrieron stops y órdenes limit de compra en la zona $70,490-$70,520
```

#### Parámetros de Detección

```python
SWEEP_WINDOW_MS    = 100    # ms — ventana de agrupación de trades
SWEEP_MIN_LEVELS   = 3      # mínimo 3 niveles de precio únicos
SWEEP_MIN_VOLUME   = 0.05   # BTC — volumen mínimo
SWEEP_DEBOUNCE_MS  = 1000   # ms — evita re-registrar el mismo sweep
SWEEP_ACTIVE_WINDOW_MS = 30_000  # el sweep permanece "activo" 30 segundos
```

#### Lógica de Detección

```
Para cada trade que llega:
  1. Agregar al buffer (últimos 500ms)
  2. Extraer ventana de los últimos 100ms
  3. Separar por lado (BUY / SELL)
  4. Para cada lado:
     a. Calcular volumen total
     b. Extraer precios únicos y ordenar
     c. Verificar progresión: BUY → precios suben, SELL → precios bajan
     d. Si ≥3 niveles únicos Y volumen ≥ 0.05 BTC → SWEEP DETECTADO
```

#### Score de Intensidad

El score combina las 3 dimensiones del sweep:

```python
score = volume * levels * (price_range / 10.0)
```

| Variable | Ejemplo | Peso |
|----------|---------|------|
| `volume` | 0.84 BTC | Alto volumen = más presión |
| `levels` | 7 niveles | Más niveles = más liquidez barrida |
| `price_range / 10` | $40 / 10 = 4.0 | Rango mayor = movimiento más violento |

**Ejemplo:** score = 0.84 × 7 × (40/10) = **23.52**

El score se compara contra el historial (percentil rank) para clasificar:

| Percentil del Score | Clasificación | Interpretación |
|--------------------|---------------|----------------|
| ≥ P90 | `EXTREME` 🔴 | Sweep excepcional — raro, movimiento institucional masivo |
| ≥ P75 | `STRONG` 🟡 | Sweep significativo — atención alta |
| ≥ P50 | `NORMAL` ⚪ | Sweep de magnitud normal |
| < P50 | `WEAK` ⬛ | Sweep pequeño, posible ruido |

#### Timeframes y Almacenamiento

El detector **no opera por timeframes de velas** — trabaja en tiempo real a nivel de tick. Pero mantiene ventanas deslizantes y snapshots por horizonte:

**Ventanas deslizantes (siempre activas):**

| Ventana | Duración | Uso |
|---------|----------|-----|
| `_window_5m` | Últimos 5 minutos | Actividad reciente de scalping |
| `_window_15m` | Últimos 15 minutos | Contexto intradía corto |
| `_window_1h` | Última hora | Contexto intradía amplio |

**Historial de snapshots para percentiles:**

| Ventana | Snapshots | Horizonte | Cuándo se guarda |
|---------|-----------|-----------|-----------------|
| 5m | 96 snapshots | ≈ 8 horas | Al cierre de cada vela 5m |
| 15m | 64 snapshots | ≈ 16 horas | Al cierre de cada vela 15m |
| 1h | 24 snapshots | ≈ 1 día | Al cierre de cada vela 1h |

**¿Se resetea?** No — las ventanas son deslizantes (FIFO), los snapshots también. No hay reset diario ni semanal para este indicador.

**Lista reciente:** `deque(maxlen=20)` — últimos 20 sweeps detectados.

#### Percentiles por Ventana

Cada ventana calcula dos percentiles vs su historial:

| Percentil | Qué mide | Interpretación |
|-----------|----------|---------------|
| `count_pct` | Frecuencia de sweeps en la ventana | P90+ = muchos sweeps = mercado muy activo |
| `score_pct` | Intensidad del sweep más fuerte de la ventana | P90+ = sweep excepcional reciente |

#### Indicadores que Produce

**Estado del último sweep (activo 30s):**

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `sweep_detected` | bool | True si hubo sweep en los últimos 30s |
| `sweep_direction` | str/None | "BUY" o "SELL" |
| `sweep_volume` | float | Volumen del sweep (BTC) |
| `sweep_price_range` | float | Rango de precio traversado (USD) |
| `sweep_levels` | int | Niveles únicos de precio traversados |
| `sweep_score` | float | Score de intensidad (vol × niveles × rango) |
| `sweep_intensity` | str/None | EXTREME / STRONG / NORMAL / WEAK |

**Por ventana (5m, 15m, 1h):**

| Indicador | Descripción |
|-----------|-------------|
| `sweep_count_{tf}` | Total de sweeps en la ventana |
| `sweep_buy_{tf}` | Sweeps compradores |
| `sweep_sell_{tf}` | Sweeps vendedores |
| `sweep_dominant_{tf}` | "BUY" / "SELL" / "BALANCED" |

**Percentiles por ventana:**

| Indicador | Descripción |
|-----------|-------------|
| `sweep_percentile_{tf}` | Dict: {count_pct, score_pct, intensity, bars_history} |

**Lista reciente:**

| Indicador | Descripción |
|-----------|-------------|
| `sweep_recent_list` | Lista de últimos 20 sweeps con: {timestamp, direction, volume, price_range, levels, score} |

#### Tabla Frontend — SWEEPS

**Panel de último sweep activo** (visible solo cuando `sweep_detected=True`):
- Dirección (BUY ↑ / SELL ↓), badge de intensidad (EXTREMO/FUERTE/NORMAL/DÉBIL), volumen, rango y niveles

**Panel multi-ventana (siempre visible):**
7 columnas: VNT | TOT | BUY | SELL | DOM | Cnt% | Scr%

| Columna | Descripción |
|---------|-------------|
| VNT | Ventana: 5m, 15m, 1h |
| TOT | Total sweeps en ventana |
| BUY | Sweeps compradores |
| SELL | Sweeps vendedores |
| DOM | Dominance (BUY/SELL/BAL) |
| Cnt % | Percentil de frecuencia (P90+ rojo, P75+ amarillo) |
| Scr % | Percentil de intensidad del score máximo |

**Lista de sweeps recientes:** últimos 10, más reciente primero.

**Border amarillo** cuando hay sweep activo en los últimos 30s.

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC

Trades en ventana 14:34:58.000 - 14:34:58.095 (95ms):
  14:34:58.012 - BUY  0.08 BTC @ 70,490
  14:34:58.023 - BUY  0.12 BTC @ 70,495
  14:34:58.041 - BUY  0.15 BTC @ 70,502
  14:34:58.058 - BUY  0.22 BTC @ 70,510
  14:34:58.071 - BUY  0.18 BTC @ 70,520
  14:34:58.089 - BUY  0.09 BTC @ 70,530

Detección:
  side = BUY
  total_vol = 0.84 BTC ≥ 0.05 ✅
  unique_prices = [70490, 70495, 70502, 70510, 70520, 70530] = 6 niveles ≥ 3 ✅
  progresión = ascendente ✅
  price_range = 70530 - 70490 = 40 USD

  score = 0.84 × 6 × (40/10) = 0.84 × 6 × 4.0 = 20.16

Historial de scores 5m (últimas 96 barras):
  percentil del score 20.16 en el historial = P82 → STRONG

Indicadores publicados:
  sweep_detected    = True
  sweep_direction   = "BUY"
  sweep_volume      = 0.84 BTC
  sweep_price_range = 40.0 USD
  sweep_levels      = 6
  sweep_score       = 20.16
  sweep_intensity   = "STRONG"

  sweep_count_5m    = 3
  sweep_buy_5m      = 3
  sweep_sell_5m     = 0
  sweep_dominant_5m = "BUY"

  sweep_percentile_5m = {count_pct: 75.0, score_pct: 82.0, intensity: "STRONG"}
```

**Interpretación:** Sweep comprador fuerte (P82 en score histórico) — barrió 6 niveles de liquidez vendedora en 95ms con 0.84 BTC. En los últimos 5 minutos hubo 3 sweeps compradores (P75 en frecuencia). Si el precio cierra por encima de la zona barrida → continuación alcista. Si rechaza y vuelve a $70,490 → false breakout, posible short.

#### Cómo se Usa en el Motor de Señales

```yaml
# Sweep activo como confirmación de momentum
optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "sweep_detected"
      operator: "=="
      value: true
      description: "Sweep de liquidez activo (<30s)"

    - module: "orderflow"
      indicator: "sweep_dominant_5m"
      operator: "=="
      value: "BUY"
      description: "Dominancia compradora en sweeps 5m"
```

**Señales de alta confianza:**
- `sweep_intensity=EXTREME + direction=BUY` → entrada agresiva institucional → scalp long con SL bajo la zona barrida
- `sweep_intensity=EXTREME + direction=SELL` → distribución masiva → scalp short
- `sweep_count_5m P90+ + dominant=BUY` → sesión de compradores activos → sesgo alcista para todas las entradas
- `sweep_detected=True + absorption_sell=True (mismo TF)` → sweep de compra + absorción de venta = posible techo → no entrar long

#### Addendum: `sweep_follow_through_{tf}` (ADR-0013, Nautilus-only)

**Motor Nautilus únicamente** (`backend_nautilus/indicators/orderflow/sweep.py` — `SweepDetector.on_bar_close_ft` / `SweepActor.on_bar`). Sin contraparte Legacy (net-new, ver `docs/ADR/ADR-0013-sweep-follow-through.md`).

**Qué mide:** si un sweep "llevó a algún lado" — el descriptor LAGGING de continuación/fading más predictivo identificado en la auditoría OF1.

```
sweep_follow_through_{tf} = sign · (close[T+K] − close[T]) / close[T] · 100
```

- **T** = la barra `{tf}` en la que el sweep se registró (`ts_ms <= bar_close_ts`).
- **K = 3 velas cerradas, fijo cross-TF** (15min en 5m, 45min en 15m, 3h en 1h).
- **Precio de referencia = close de barra** (NO el precio del último trade del sweep) — ambos extremos son valores de cierre de barra, reproducibles idénticamente en live/Replay/Cribado.
- **Signo:** `+1` para sweeps BUY, `−1` para sweeps SELL. Positivo = el precio continuó en la dirección del sweep (follow-through genuino); negativo = faded/absorbido.
- **Normalización:** porcentaje-de-precio (regime-independent, $30k↔$110k). NO se normaliza por ATR (evita acoplamiento cross-actor con `TechnicalIndicatorsActor`).
- **Tipo:** `float | None`. `None` hasta la primera resolución (o tras un restart live — sin seed).

**Causalidad (crítico):** mecanismo resolve-then-enroll por cierre de barra dentro de `SweepDetector` — el valor publicado en la barra T describe SIEMPRE un sweep de origen `<= T-K`, nunca la barra de origen ni ninguna barra intermedia. Best-score gana dentro de una misma barra de origen; ventanas superpuestas resuelven independientemente (FIFO, la última resolución en un cierre gana la publicación). Ver ADR-0013 §2-3 para la traza bar-by-bar completa.

**Uso en YAML:** requiere trade-aware (Cribado/Replay con ticks) — `sweep_follow_through_` es trade-only (mismo perfil que `sweep_detected`), ver `docs/BACKTEST_INDICATOR_TIERS.md`.

### 3.7 TrappedTraderDetector — Traders Atrapados

**Archivo:** `backend/indicators/orderflow/trapped.py`

#### Concepto

Un trader queda **atrapado** cuando compra o vende en un nivel de precio y el mercado se mueve en su contra sin darle tiempo a cerrar. Estos traders son predecibles porque en algún momento **deberán cerrar su posición** — los longs vendiendo para cortar pérdidas, los shorts comprando para cubrir — lo que genera flujos de órdenes forzados y direccionales.

```
Long atrapado: Entró en long @ $70,500, precio ahora @ $70,290 (-$210, -0.30%)
  → Cuanto más tiempo pasa, más presión psicológica y financiera
  → Eventualmente venderá (stop loss o capitulación)
  → Creará presión VENDEDORA adicional → niveles de entrada se convierten en resistencias

Corto atrapado: Entró en short @ $70,300, precio ahora @ $70,550 (+$250, +0.36%)
  → Stop loss por encima del entry va siendo alcanzado
  → Eventualmente comprará (stop o short covering)
  → Creará presión COMPRADORA adicional → niveles de entrada se convierten en soportes
```

**¿Por qué importa para el trading?**

Los trapped traders generan **flujos predecibles**:
- Una concentración de longs atrapados por encima del precio actual → resistencia dinámica (ventas forzadas)
- Una concentración de shorts atrapados por debajo del precio actual → soporte dinámico (compras forzadas)
- Cuanto mayor el volumen atrapado y la pérdida acumulada (loss_pct), mayor la urgencia de cerrar

No hay seed histórico desde klines. El detector requiere datos tick-by-tick para construir su mapa de zonas. Al arrancar en frío, tarda entre 30-60 barras en acumular historial significativo.

#### Lógica de Detección — Paso a Paso

La detección tiene tres fases por cada barra cerrada:

**Fase 1 — Acumulación por trade (tick a tick)**

Cada trade agresivo que llega via `aggTrade` se acumula en `_period_buf`:

```python
PRICE_BIN = 50.0  # bins de $50 fijos, sin importar el TF

level = floor(price / 50) * 50  # $70,483 → bin $70,450
_period_buf[tf][level]["buy_vol"]  += qty  # si is_buy
_period_buf[tf][level]["sell_vol"] += qty  # si not is_buy
```

El `PRICE_BIN` de $50 es fijo para todos los timeframes porque lo que nos interesa es comparar volúmenes entre niveles, no la resolución temporal. A $70.000 BTC, $50 es ≈0.07% del precio — suficientemente granular para capturar estructura intra-barra.

**Fase 2 — Cierre de barra: filtro p75 + almacenamiento en vol_map**

Al cerrar cada barra (`close_period`):

```
1. Calcular all_vols = [buy_vol + sell_vol] para todos los bins del buffer
2. Ordenar all_vols y calcular p75 (percentil 75 del volumen intra-barra)
3. Guardar p75 en _vol_history[tf] (para referencia futura)
4. Para cada bin con total_vol >= p75:
   → Almacenar en _vol_map[tf][level] = {buy_vol, sell_vol, bar_index}
5. Expirar zonas antiguas: borrar las que tengan (bar_index_actual - bar_index_zona) > MAX_BARS_AGE[tf]
6. Limpiar _period_buf[tf] = {}
```

El filtro p75 asegura que solo los niveles con **actividad significativa** se guarden — no ruido de baja liquidez.

**Fase 3 — Consulta: umbral adaptativo por TF**

Al llamar `get_trapped(tf)`, el detector compara el precio actual contra cada zona guardada:

```
threshold_usd = precio_actual * TRAP_THRESHOLD_PCT[tf] / 100

Para cada zona en vol_map[tf]:
  Si buy_vol > 0 Y precio_actual < nivel - threshold_usd:
    → Long atrapado (compró aquí, precio cayó más del threshold)
    → loss_pct = (nivel - precio_actual) / nivel * 100

  Si sell_vol > 0 Y precio_actual > nivel + threshold_usd:
    → Short atrapado (vendió aquí, precio subió más del threshold)
    → loss_pct = (precio_actual - nivel) / nivel * 100
```

Las zonas se ordenan por `loss_pct` descendente (las más atrapadas primero). Se retornan hasta 20 zonas por lado.

#### Umbral Adaptativo — TRAP_THRESHOLD_PCT

En v1 el umbral era fijo en $100 USD. El problema: a $40.000 BTC, $100 = 0.25% — muy amplio. A $100.000 BTC, $100 = 0.10% — muy estrecho. Y lo que cuenta como "trampa" varía por horizonte temporal: un scalper en 5m se siente atrapado con 0.15% de movimiento en contra; un trader diario en 4h no se inquieta hasta que el precio se movió 0.60%.

```python
TRAP_THRESHOLD_PCT = {
    "5m":  0.15,   # % del precio actual
    "15m": 0.20,
    "1h":  0.35,
    "4h":  0.60,
    "1D":  1.00,
}
```

**Ejemplo a precio BTC = $70,000:**

| TF | Threshold % | Threshold USD | Interpretación |
|----|-------------|---------------|----------------|
| 5m | 0.15% | **$105** | Scalper — atrapado en $105 de movimiento adverso |
| 15m | 0.20% | **$140** | Intradía corto — necesita más confirmación |
| 1h | 0.35% | **$245** | Intradía — buffer para ruido normal |
| 4h | 0.60% | **$420** | Contexto — movimiento significativo de sesión |
| 1D | 1.00% | **$700** | Macro — solo trampas estructurales |

**Ejemplo a precio BTC = $95,000:**

| TF | Threshold USD equivalente |
|----|--------------------------|
| 5m | **$142.50** |
| 15m | **$190.00** |
| 1h | **$332.50** |
| 4h | **$570.00** |
| 1D | **$950.00** |

El threshold escala automáticamente con el precio — sin intervención manual.

#### Timeframes Disponibles

| TF | Horizonte | Zonas típicas | Uso principal |
|----|-----------|---------------|---------------|
| **5m** | ≈ 8h (96 barras) | Trampas de scalping recientes | Timing de entrada/salida en scalp |
| **15m** | ≈ 16h (64 barras) | Trampas intradía del día actual | Sesgo para trades intradía |
| **1h** | ≈ 1 día (24 barras) | Trampas de la sesión entera | Niveles de soporte/resistencia dinámica |
| **4h** | ≈ 7 días (42 barras) | Trampas de la semana | Contexto macro para filtros |
| **1D** | ≈ 1 mes (30 barras) | Trampas estructurales | Solo para IA y contexto de largo plazo |

#### Almacenamiento: vol_map vs vol_history vs snap_history

```
_period_buf[tf]          — Buffer intra-barra. Acumula buy_vol/sell_vol por bin de precio.
                           Se limpia al cierre de cada barra. No persiste entre barras.

_vol_map[tf]             — Mapa de zonas significativas (p75+). Persiste entre barras.
                           Clave: nivel de precio (bin $50). Valor: {buy_vol, sell_vol, bar_index}
                           Las zonas expiran cuando (bar_index_actual - bar_index_zona) > MAX_BARS_AGE[tf]

_vol_history[tf]         — Historial del p75 intra-barra por TF. deque(maxlen=TRAPPED_LOOKBACK[tf])
                           Guarda el p75 de cada barra cerrada. Usado internamente para el filtro de
                           significancia. No se expone como indicador.

_snap_history[tf]        — Historial de snapshots de actividad trapped al cierre de cada barra.
                           Guarda: {longs_count, shorts_count, total_count, total_volume, max_loss_pct}
                           SOLO para 5m/15m/1h — estos TFs tienen suficiente actividad para percentiles.
                           4h y 1D NO tienen snap_history porque cambian muy lento.
```

**Parámetros de capacidad:**

```python
TRAPPED_LOOKBACK = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}
# Mapa unificado — mismo horizonte que Delta/CVD/Absorption/Sweep

MAX_BARS_AGE = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}
# Idéntico a TRAPPED_LOOKBACK — una zona vive exactamente el horizonte del TF

TRAPPED_SNAPSHOT_HISTORY = {"5m": 96, "15m": 64, "1h": 24}
# 4h y 1D excluidos — muy pocas barras para estadísticas confiables
```

**¿Hay reset diario/semanal?** No. Las zonas simplemente expiran por antigüedad (`MAX_BARS_AGE`). No existe ningún reset programado por hora, día o semana.

#### Análisis de Percentiles — snapshot_window()

Para los TFs con `snap_history` (5m, 15m, 1h), al cierre de cada barra el módulo llama `snapshot_window(tf)`. Esta función:

```
1. Llama get_trapped(tf) para obtener el estado actual de zonas
2. Calcula:
   - longs_count  = len(longs)
   - shorts_count = len(shorts)
   - total_count  = longs_count + shorts_count
   - total_volume = sum(buy_vol + sell_vol para todas las zonas)
   - max_loss_pct = máxima pérdida entre todas las zonas
3. Guarda el snapshot en _snap_history[tf]
4. Debounce de 10 segundos para evitar duplicados al cierre de barra
```

Luego `get_percentile_stats(tf)` compara el estado actual contra ese historial:

```python
longs_pct  = percentile_rank(len(longs),  hist_longs_counts)
shorts_pct = percentile_rank(len(shorts), hist_shorts_counts)
vol_pct    = percentile_rank(total_vol,   hist_volumes)

# Severidad: usa el percentil más alto de los tres
max_pct  = max(longs_pct, shorts_pct, vol_pct)
severity = clasificar(max_pct)
```

La severidad se basa en el **máximo** porque si cualquier dimensión (conteo de longs, conteo de shorts, o volumen total) está en percentil extremo, la situación es notable aunque las otras no lo sean.

**Clasificación de severidad:**

| Percentil (max) | Severidad | Badge |
|-----------------|-----------|-------|
| ≥ 90 | `EXTREME` 🔴 | Fondo rojo — situación excepcional de traders atrapados |
| ≥ 75 | `STRONG` 🟡 | Fondo naranja — acumulación notable, atención alta |
| ≥ 50 | `NORMAL` ⬜ | Fondo gris oscuro — actividad normal |
| < 50 | `WEAK` ⬛ | Fondo casi negro — pocas zonas o volumen bajo |
| N/A (< 5 snaps) | `UNKNOWN` — | Sin historial suficiente aún |

Mínimo 5 snapshots para calcular percentiles. Si hay menos, `severity=None`, `longs_count_pct=None`, etc.

**Dominancia:**

```python
if len(longs) > len(shorts) * 1.3:
    dominant = "LONGS"    # Longs atrapados dominan → presión VENDEDORA (bearish)
elif len(shorts) > len(longs) * 1.3:
    dominant = "SHORTS"   # Shorts atrapados dominan → presión COMPRADORA (bullish)
else:
    dominant = "BALANCED" # Ambos lados similares
```

Nota contraintuitiva: `dominant="LONGS"` significa que HAY MUCHOS LONGS ATRAPADOS — y eso es una señal **bearish** porque ellos eventualmente venderán. `dominant="SHORTS"` es señal **bullish** (forzados a comprar).

#### Indicadores que Produce (16 por TF × 5 TFs = 80 indicadores)

**Indicadores originales (10 — compatibilidad con YAML y Motor de Señales):**

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `trapped_longs_active_{tf}` | bool | `True` si hay al menos una zona de longs atrapados |
| `trapped_longs_count_{tf}` | int | Número de zonas de $50 con longs atrapados |
| `trapped_longs_volume_{tf}` | float | Volumen buy total de todas las zonas de longs (BTC) |
| `trapped_longs_zones_{tf}` | list | Hasta 10 zonas: `{level, buy_vol, sell_vol, bars_ago, loss_pct}` |
| `trapped_longs_nearest_{tf}` | dict/None | La zona de longs con mayor `loss_pct` (la más atrapada) |
| `trapped_shorts_active_{tf}` | bool | `True` si hay al menos una zona de shorts atrapados |
| `trapped_shorts_count_{tf}` | int | Número de zonas de $50 con shorts atrapados |
| `trapped_shorts_volume_{tf}` | float | Volumen sell total de todas las zonas de shorts (BTC) |
| `trapped_shorts_zones_{tf}` | list | Hasta 10 zonas: `{level, buy_vol, sell_vol, bars_ago, loss_pct}` |
| `trapped_shorts_nearest_{tf}` | dict/None | La zona de shorts con mayor `loss_pct` (la más atrapada) |

**Indicadores nuevos v2.0 (6 — análisis histórico y severidad):**

| Indicador | Tipo | Descripción |
|-----------|------|-------------|
| `trapped_longs_count_pct_{tf}` | float/None | Percentil del conteo de longs vs historial (0-100). Solo 5m/15m/1h |
| `trapped_shorts_count_pct_{tf}` | float/None | Percentil del conteo de shorts vs historial (0-100). Solo 5m/15m/1h |
| `trapped_volume_pct_{tf}` | float/None | Percentil del volumen total atrapado vs historial (0-100). Solo 5m/15m/1h |
| `trapped_severity_{tf}` | str/None | Clasificación: `EXTREME` / `STRONG` / `NORMAL` / `WEAK` / `UNKNOWN` |
| `trapped_dominant_{tf}` | str | Qué lado domina: `LONGS` (→bearish) / `SHORTS` (→bullish) / `BALANCED` |
| `trapped_max_loss_pct_{tf}` | float | Mayor `loss_pct` entre todas las zonas activas (0.0 si no hay ninguna) |

**Estructura de cada zona en `trapped_longs_zones_{tf}` / `trapped_shorts_zones_{tf}`:**

```python
{
    "level":    70450.0,    # Precio del bin ($50) — esquina inferior del nivel
    "buy_vol":  2.3480,     # Volumen comprador acumulado en ese bin (BTC)
    "sell_vol": 0.1240,     # Volumen vendedor acumulado en ese bin (BTC)
    "bars_ago": 12,         # Cuántas barras atrás fue registrado este nivel
    "loss_pct": 0.38,       # Pérdida acumulada de la zona (% del precio del nivel)
}
```

#### Ejemplo Completo

```
Timestamp: 2026-03-26 14:35:00 UTC
Precio actual: $70,290
Timeframe: 5m (threshold = 0.15%)
threshold_usd = $70,290 × 0.15 / 100 = $105.44

───────────────────────────────────────────────────────
vol_map[5m] después de 40 barras activas:
───────────────────────────────────────────────────────
Nivel $71,000 │ buy_vol=3.84, sell_vol=0.42 │ bar 29 (11 barras atrás)
Nivel $70,550 │ buy_vol=1.72, sell_vol=0.08 │ bar 33 (7 barras atrás)
Nivel $70,500 │ buy_vol=0.41, sell_vol=2.18 │ bar 36 (4 barras atrás)
Nivel $70,450 │ buy_vol=1.25, sell_vol=0.33 │ bar 38 (2 barras atrás)
Nivel $70,200 │ buy_vol=0.18, sell_vol=1.65 │ bar 31 (9 barras atrás)
───────────────────────────────────────────────────────

Evaluación de cada zona (precio actual $70,290, threshold $105.44):

Nivel $71,000:
  buy_vol > 0 ✅ → precio < 71,000 - 105.44 = 70,894.56 ✅ ($70,290 < $70,894)
  loss_pct = (71,000 - 70,290) / 71,000 × 100 = 1.00%
  → LONG ATRAPADO (perdiendo 1.00%)

Nivel $70,550:
  buy_vol > 0 ✅ → precio < 70,550 - 105.44 = 70,444.56 ✅ ($70,290 < $70,444)
  loss_pct = (70,550 - 70,290) / 70,550 × 100 = 0.37%
  → LONG ATRAPADO (perdiendo 0.37%)

Nivel $70,500:
  sell_vol > 0 ✅ → precio > 70,500 + 105.44 = 70,605.44? NO ($70,290 < $70,605)
  → NO ATRAPADO (precio no subió suficiente)

Nivel $70,450:
  buy_vol > 0 ✅ → precio < 70,450 - 105.44 = 70,344.56? NO ($70,290 > $70,344? NO)
    Espera: $70,290 < $70,344.56 ✅ ($70,290 < $70,344)
  loss_pct = (70,450 - 70,290) / 70,450 × 100 = 0.23%
  → LONG ATRAPADO (perdiendo 0.23%)

Nivel $70,200:
  sell_vol > 0 ✅ → precio > 70,200 + 105.44 = 70,305.44? NO ($70,290 < $70,305)
  → NO ATRAPADO (threshold no alcanzado)

───────────────────────────────────────────────────────
Resultado:
───────────────────────────────────────────────────────
longs = [
  {level: 71000, buy_vol: 3.84, sell_vol: 0.42, bars_ago: 11, loss_pct: 1.00},
  {level: 70550, buy_vol: 1.72, sell_vol: 0.08, bars_ago:  7, loss_pct: 0.37},
  {level: 70450, buy_vol: 1.25, sell_vol: 0.33, bars_ago:  2, loss_pct: 0.23},
]  ← ordenados por loss_pct desc

shorts = []  ← ningún short atrapado en este momento

trapped_longs_active_5m       = True
trapped_longs_count_5m        = 3
trapped_longs_volume_5m       = 3.84 + 1.72 + 1.25 = 6.81 BTC
trapped_longs_nearest_5m      = {level: 71000, loss_pct: 1.00, ...}
trapped_shorts_active_5m      = False
trapped_shorts_count_5m       = 0
trapped_shorts_volume_5m      = 0.0
trapped_dominant_5m           = "LONGS"   (3 > 0 × 1.3)
trapped_max_loss_pct_5m       = 1.00

───────────────────────────────────────────────────────
Cálculo de percentiles (snap_history tiene 40 snapshots):
───────────────────────────────────────────────────────
hist_longs_count  → últimas 40 barras: avg=1.2, max=5
hist_shorts_count → últimas 40 barras: avg=0.8, max=4
hist_volumes      → últimas 40 barras: avg=2.4 BTC, max=12.1 BTC

longs_count_pct = percentile_rank(3, hist) = 80.0   ← 3 longs en P80
shorts_count_pct = percentile_rank(0, hist) = 15.0
volume_pct       = percentile_rank(6.81, hist) = 88.0

max_pct  = max(80.0, 15.0, 88.0) = 88.0 → STRONG (≥75, <90)
severity = "STRONG"

trapped_longs_count_pct_5m  = 80.0
trapped_shorts_count_pct_5m = 15.0
trapped_volume_pct_5m       = 88.0
trapped_severity_5m         = "STRONG"
```

**Interpretación:** Hay 3 zonas de longs atrapados (P80 en frecuencia histórica, P88 en volumen) con 6.81 BTC de volumen buy acumulado. La zona más crítica es $71.000 con 1.00% de pérdida — esos compradores están bajo presión importante. La severidad STRONG indica que la situación es notable pero no excepcional. Dominancia LONGS → sesgo bajista mientras esas zonas existan. Esperar que el precio suba hacia $71.000 para ver cómo reacciona: si los longs capitularon → breakout real; si el volumen sell aumenta → resistencia renovada.

#### Tabla Frontend — TRADERS ATRAPADOS

**Selector de TF:** Botones 5m / 15m / 1h / 4h / 1D en el header. Cada TF tiene su color `tfColor()`.

**Borde dinámico de severidad:**
- `EXTREME` → borde rojo `#ef4444`
- `STRONG` → borde naranja/amarillo `#f59e0b`
- Otros → borde gris oscuro `#1e293b`

**Panel de resumen (2×2 grid):**

| Celda | Contenido |
|-------|-----------|
| Longs | Conteo de zonas de longs + badge P{percentil} |
| Shorts | Conteo de zonas de shorts + badge P{percentil} |
| Severidad | Badge `EXTREME` / `STRONG` / `NORMAL` / `WEAK` |
| Presión | Badge `LONGS` (verde) / `SHORTS` (rojo) / `BALANCED` (gris) |

**Colores de badges percentil:**

| Rango | Color badge | Significado |
|-------|-------------|-------------|
| P90+ | Fondo rojo `#7f1d1d`, texto `#fca5a5` | Excepcional — top 10% histórico |
| P75-89 | Fondo naranja `#78350f`, texto `#fcd34d` | Notable — top 25% |
| P50-74 | Fondo cyan oscuro `#164e63`, texto `#67e8f9` | Sobre la mediana |
| < P50 | Fondo gris `#1e293b`, texto `#94a3b8` | Normal o bajo |

**Lista de zonas — columnas:**

| Col | Ancho | Contenido |
|-----|-------|-----------|
| Nivel ($) | 90px | Precio del bin (fuente verde para longs, roja para shorts) |
| Vol (BTC) | 65px | `buy_vol + sell_vol` de la zona |
| Barras | 55px | `bars_ago` — antigüedad de la zona en barras |
| Pérdida% | 55px | `loss_pct` — pérdida acumulada (siempre rojo) |

Se muestran hasta 5 zonas de longs y hasta 5 de shorts.

**Footer:** Pérdida máxima (`trapped_max_loss_pct_{tf}`) cuando `> 0`.

**Estado vacío:** "Sin traders atrapados detectados" si `!longsActive && !shortsActive`.

#### Cómo se Usa en el Motor de Señales

```yaml
# Shorts atrapados como soporte → sesgo bullish (forced buyers above)
required_conditions:
  - module: "orderflow"
    indicator: "trapped_shorts_active"
    timeframe: "5m"
    operator: "=="
    value: true
    description: "Shorts atrapados activos en 5m → presión compradora latente"

# Longs atrapados como filtro anti-entry (resistencia dinámica)
context_filters:
  - indicator: "trapped_longs_active_4h"
    op: "=="
    value: false
    description: "Sin longs atrapados 4H por encima (evitar entrar contra resistencia)"

# Severidad para aumentar confianza en la señal
optional_conditions:
  min_required: 1
  conditions:
    - module: "orderflow"
      indicator: "trapped_severity"
      timeframe: "5m"
      operator: "in"
      value: ["STRONG", "EXTREME"]
      description: "Presión de traders atrapados notable (P75+)"
```

**Señales de alta confianza:**

- `trapped_shorts_active_5m=True + severity=EXTREME + dominant=SHORTS` → concentración excepcional de shorts atrapados → soporte muy fuerte debajo del precio → óptimo para entradas long en pullback
- `trapped_longs_active_4h=True + trapped_longs_count_4h >= 3` → múltiples zonas de resistencia estructural semanal → evitar longs hasta que esas zonas se limpien o el precio las supere con volumen
- `trapped_dominant_5m=LONGS + trapped_dominant_15m=LONGS` → confluencia multi-TF de presión vendedora → sesgo bajista para scalping e intradía
- `trapped_max_loss_pct_1h >= 0.5` → la zona más atrapada lleva ≥0.5% de pérdida → dolor financiero real → probabilidad alta de cierre inminente de esas posiciones

### 3.8 LiquidationTracker — Liquidaciones Forzadas

#### Concepto actual

El `LiquidationTracker` consume el stream `forceOrder` de Binance y lo separa en dos capas:

1. **RAW event tape**: eventos individuales de liquidación, listos para el panel `RAW LIQUIDATIONS`.
2. **OF summary**: agregación interpretada por timeframe, lista para `LIQUIDATIONS (OF)`.

La traducción es la misma en todo el sistema:

```
side=BUY  → liquidación de SHORTS → compra forzada → presión alcista
side=SELL → liquidación de LONGS  → venta forzada  → presión bajista
```

#### Timeframes y horizontes

Trabaja en los 5 timeframes operativos y usa el mismo mapa de horizonte de Delta/CVD:

| TF | Horizonte | Barras retenidas |
|----|-----------|------------------|
| 5m | 8h  | 96 |
| 15m | 16h | 64 |
| 1h | 1d | 24 |
| 4h | 7d | 42 |
| 1D | 1m | 30 |

#### Qué se guarda y por cuánto tiempo

**RAW tape**
- `liq_recent_list`: últimos **50** eventos para UI/WS.
- Historial interno adicional: hasta **200** eventos enriquecidos.

**Resumen por timeframe**
- Ventana temporal activa: `window_seconds = timeframe_en_segundos × barras_retenidas`.
- Historial de snapshots: `deque(maxlen=<barras_retenidas>)` por TF.
- Campos como `liq_history_bars_{tf}` reflejan cuántos snapshots cerrados hay para ese TF.

**Ventana de cascada**
- 60s, independiente de la vela.
- `CASCADE_MIN_COUNT = 10`.

#### Reset / expiración

- No existe reset diario operativo.
- `reset_daily()` es no-op.
- El tape y los resúmenes se comportan como rolling windows.
- Los snapshots viejos salen por `deque(maxlen=...)`.
- La cascada expira por tiempo real (60s), no por cierre de vela.

#### Readiness / madurez

Estados reales:

- `warming_up`: menos de **1** snapshot cerrado o menos de **2** eventos.
- `preliminary`: ya hay mínimo de arranque, pero todavía no alcanza madurez.
- `mature`: **5+** snapshots cerrados y **3+** eventos.

Lectura práctica:

- **warming_up** = todavía no hay base suficiente; solo tape bruto.
- **preliminary** = baseline en construcción; sirve para contexto, no para conclusiones fuertes.
- **mature** = ya hay base estadística suficiente para interpretar dominancia, contexto y percentiles.

#### Cascade rules

Una **cascade** es una ráfaga de liquidaciones en 60s. Se activa si hay al menos 10 eventos del mismo lado dentro de esa ventana.

La dirección se decide por:
1. conteo dominante, y si empatan
2. notional liquidado (`value_usd`).

Campos:
- `liq_cascade_active`
- `liq_cascade_direction` → `LONG_LIQUIDATION` / `SHORT_LIQUIDATION`
- `liq_cascade_volume`
- `liq_cascade_count`

#### RAW tape vs OF summary

**RAW tape (`liq_recent_list`)**
- Solo muestra eventos reales del stream.
- No usa etiquetas de squeeze/exhaustion.
- En UI debe leerse como `LIVE TAPE`, `BASELINE BUILDING`, `WARM-UP` o `NO EVENTS`.
- Puede mostrar `CASCADE` cuando aplique.

**OF summary (`liq_*_{tf}`)**
- Resume la ventana activa por TF.
- Aquí sí aparecen dominancia, señal, contexto, severidad y percentiles.
- Cuando el TF no es `mature`, la interpretación fuerte se degrada a lectura neutra.

#### Indicadores principales y lectura de trading

| Indicador | Qué significa | Lectura trading |
|-----------|---------------|-----------------|
| `liq_recent_list` | Tape crudo de eventos | Úsalo como trigger, no como tesis completa |
| `liq_long_volume_{tf}` / `liq_short_volume_{tf}` | BTC liquidado por lado | Mide qué lado está siendo barrido |
| `liq_long_count_{tf}` / `liq_short_count_{tf}` | Conteo de eventos por lado | Muestra frecuencia del flujo forzado |
| `liq_total_volume_{tf}` / `liq_total_count_{tf}` / `liq_total_value_usd_{tf}` | Tamaño total de la ventana | Mide intensidad del episodio |
| `liq_imbalance_pct_{tf}` | `(short - long) / total × 100` | **Positivo = dominan shorts liquidados** (sesgo alcista). **Negativo = dominan longs liquidados** (sesgo bajista). |
| `liq_dominant_{tf}` | `LONGS` / `SHORTS` / `BALANCED` | Lado que domina la ventana; se oculta a `BALANCED` hasta madurez |
| `liq_signal_{tf}` | `LONG_SQUEEZE` / `SHORT_SQUEEZE` / `BALANCED` | Señal interpretada; se degrada a `BALANCED` hasta madurez |
| `liq_context_{tf}` | `CONTINUATION` / `EXHAUSTION` / `NEUTRAL` | Si el flujo forzado sigue o se agota; se degrada a `NEUTRAL` hasta madurez |
| `liq_severity_{tf}` | `WARMING_UP` / `LOW` / `NORMAL` / `HIGH` / `EXTREME` | Intensidad estadística del episodio, no dirección |
| `liq_above_avg_{tf}` | True si supera 1.5× el promedio de las últimas 5 snapshots | Señala aceleración anómala; solo útil con baseline madura |
| `liq_readiness_{tf}` | `warming_up` / `preliminary` / `mature` | Nivel real de confianza estructural |
| `liq_confidence_score_{tf}` | 0-100 | Confianza sintética; solo es fiable cuando el TF es `mature` |
| `liq_raw_dominant_{tf}` / `liq_raw_signal_{tf}` / `liq_raw_context_{tf}` | Lectura sin gating | Útil para debug y para ver la verdad cruda aunque aún no haya madurez |
| `liq_value_percentile_{tf}` / `liq_count_percentile_{tf}` | Percentil vs historial del mismo TF | **Solo válidos en `mature`**; antes van en `None` |
| `liq_percentile_ready_{tf}` | Booleano de madurez estadística | Debe ser `True` antes de confiar en Pv/Pc |
| `liq_window_label_{tf}` | `8h`, `16h`, `1d`, `7d`, `1m` | Horizonte visible para UI |

#### Cómo leerlo en trading

- **SHORTS dominando + precio sube** → squeeze alcista en continuación.
- **SHORTS dominando + precio cae** → squeeze agotado; posible fade/reversión.
- **LONGS dominando + precio cae** → flush bajista en continuación.
- **LONGS dominando + precio sube** → venta forzada agotada; posible rebote.
- **Cascade + HIGH/EXTREME** → evento real, no ruido.
- **Above avg + mature + percentiles altos** → episodio excepcional; suele importar más para scalping e intradía.

#### Reglas de validez de baseline, percentiles y confianza

- `liq_value_percentile_{tf}` y `liq_count_percentile_{tf}` **no son válidos** en warm-up/preliminary.
- `liq_confidence_score_{tf}` existe antes de madurez, pero **no debe interpretarse como confianza operable** hasta `mature`.
- `liq_above_avg_{tf}` solo se activa cuando hay baseline madura.
- La UI debe ocultar o degradar los campos de contexto fuerte hasta que `liq_readiness_{tf} == mature`.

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

El **Footprint** es el Volume Profile por barra. Muestra, para la barra viva en formación, el desglose de buy/sell volume en cada nivel de precio y permite ver cómo se construye la huella hasta el cierre del timeframe:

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

El `FootprintCalculator` responde la pregunta:

> **¿En qué niveles exactos de precio se ejecutó el volumen agresivo dentro de cada barra, y quién dominó en cada nivel: compradores o vendedores?**

A diferencia de un volume profile clásico agregado por sesión o por día, aquí el profile está **anclado a cada barra individual**. Eso permite leer:

- **VPOC** de la barra (nivel con mayor aceptación de volumen)
- **VAH / VAL** de la barra (área de valor del 70%)
- **delta por nivel** (`buy_vol - sell_vol`)
- **single prints** (vacíos/gaps entre niveles operados)
- **high volume nodes / low volume nodes**
- **naked VPOCs** que quedan como niveles de referencia para barras futuras

En la arquitectura actual, el lifecycle temporal del Footprint está gobernado por el **Aggregator**. Es decir:

- el **Aggregator** decide cuándo una barra abre y cuándo una barra cierra
- el **FootprintCalculator** ya **no** hace rollover autónomo por timestamp del trade
- el footprint solo:
  - abre una barra cuando el Aggregator lo ordena
  - acumula trades dentro de esa barra
  - la cierra cuando el Aggregator confirma el cierre del periodo

Este punto es importante porque evita corrupción de estado cuando un trade cruza de periodo antes de que el cierre del Aggregator llegue al módulo.

#### Barras vivas vs barras cerradas

El calculador mantiene dos vistas separadas:

| Vista | Qué contiene | Retención | Reset |
|-------|--------------|-----------|-------|
| **Viva** | Perfil actual por nivel (`buy_vol`, `sell_vol`, `total_vol`, `delta`) + timing + estado de la barra (`AWAITING_TRADES` / `ACTIVE`) | **Solo 1 barra activa por timeframe** | Se reinicia cuando el Aggregator abre el nuevo bloque |
| **Cerrada** | Resumen final de la barra (`VPOC`, `VAH`, `VAL`, `profile`, `single_prints`, `high_vol_nodes`, `low_vol_nodes`, `poc_delta`) | **`deque(maxlen=20)` por timeframe** | FIFO: al entrar una barra cerrada nueva, la más antigua sale del deque |

#### Timeframes en los que funciona

El backend calcula footprint cerrado y `current VPOC live` para todos los timeframes del módulo Order Flow:

| Timeframe | Duración real | ¿Hay `footprint_vpoc_live_*`? | ¿Hay panel live completo en frontend? | Retención de barras cerradas |
|-----------|---------------|-------------------------------|---------------------------------------|-------------------------------|
| `5m` | 5 minutos | Sí | No | 20 barras |
| `15m` | 15 minutos | Sí | No | 20 barras |
| `1h` | 1 hora | Sí | Sí | 20 barras |
| `4h` | 4 horas | Sí | Sí | 20 barras |
| `1D` | 1 día | Sí | Sí | 20 barras |

Resumen práctico:

- **Footprint cerrado**: funciona en `5m`, `15m`, `1h`, `4h`, `1D`
- **Live VPOC mínimo** (`footprint_vpoc_live_*`, `footprint_poc_delta_live_*`): funciona en `5m`, `15m`, `1h`, `4h`, `1D`
- **Live footprint completo del panel**: solo en `1h`, `4h`, `1D`

La razón de esta separación es visual y operativa:

- `5m` y `15m` son útiles para cálculo y señal interna, pero para un panel visual de huella viva suelen ser demasiado rápidos y ruidosos
- `1h`, `4h` y `1D` permiten ver la formación progresiva de la huella con lectura más limpia y más útil para contexto

#### Cómo se almacena la data

El almacenamiento NO es ilimitado. El módulo usa dos capas:

##### 1) Barra viva activa

Por cada timeframe existe una sola estructura activa:

```python
_active[tf] = _ActiveBar(...)
```

Esa estructura contiene:

- `period_start_ms`
- `period_end_ms`
- `fp` → bucket por nivel de precio (bins de `$10`)
- `awaiting` → si todavía no entró el primer trade del bloque
- `last_trade_ts_ms`

Eso significa que la vista viva **solo guarda la barra actual**. No guarda 2, 3 o 10 barras en formación. Solo la actual.

##### 2) Historial de barras cerradas

Cada timeframe tiene:

```python
deque(maxlen=20)
```

Por lo tanto:

- `5m` → 20 footprints cerrados ≈ **100 minutos**
- `15m` → 20 footprints cerrados ≈ **5 horas**
- `1h` → 20 footprints cerrados ≈ **20 horas**
- `4h` → 20 footprints cerrados ≈ **80 horas (~3,3 días)**
- `1D` → 20 footprints cerrados ≈ **20 días**

Esto aplica al footprint cerrado (`footprint_vpoc_{tf}`, `footprint_profile_{tf}`, etc.).

#### En qué horario / día se resetea

El reset del footprint está **alineado a UTC** porque el Aggregator calcula el inicio del periodo con:

```python
(timestamp // duration) * duration
```

Eso produce bloques fijos anclados al reloj UTC.

| TF | Reset / cierre de la barra viva | Observación |
|----|----------------------------------|-------------|
| `5m` | Cada múltiplo de 5 minutos UTC | Ej: 10:00, 10:05, 10:10, ... |
| `15m` | Cada múltiplo de 15 minutos UTC | Ej: 10:00, 10:15, 10:30, 10:45 |
| `1h` | Cada hora UTC | Ej: 09:00, 10:00, 11:00 |
| `4h` | Cada bloque UTC de 4 horas | **00:00, 04:00, 08:00, 12:00, 16:00, 20:00 UTC** |
| `1D` | Cada día a las **00:00 UTC** | Un bloque diario completo |

Importante:

- la barra viva se cierra cuando el Aggregator detecta que llegó un trade del siguiente bloque
- inmediatamente después se abre la nueva barra viva de ese timeframe
- si la nueva barra aún no recibió trades, queda en estado `AWAITING_TRADES`

O sea: el reset no depende de un cron separado ni de `time.time()`. Depende del flujo temporal del Aggregator basado en timestamps UTC de los trades.

#### Timeframes soportados en la vista live

La visualización live del dashboard expone solo **1h / 4h / 1D** para mantener la lectura interpretable:

| TF | Horizonte | Barras cerradas almacenadas | Reset de barra viva |
|----|-----------|----------------------------|---------------------|
| 1h | 1 día | 20 | En cada cierre de hora UTC |
| 4h | 7 días | 20 | En cada cierre de bloque de 4h UTC (`00:00`, `04:00`, `08:00`, `12:00`, `16:00`, `20:00`) |
| 1D | 1 mes | 20 | A las 00:00 UTC |

> Nota: el backend sigue calculando el footprint cerrado para todos los TF del sistema, y el VPOC live mínimo para todos los TF. Pero el panel live completo solo se publica y renderiza en `1h / 4h / 1D`.

#### Exports live reales

**Footprint vivo completo (solo panel live):** se publica únicamente para `1h`, `4h` y `1D`.

| Indicador | Timeframes | Descripción |
|-----------|------------|-------------|
| `footprint_live_profile_{tf}` | `1h` / `4h` / `1D` | Perfil vivo completo por nivel (buy/sell/total/delta/share) |
| `footprint_live_vpoc_{tf}` | `1h` / `4h` / `1D` | VPOC de la barra viva |
| `footprint_live_poc_delta_{tf}` | `1h` / `4h` / `1D` | Delta en el nivel VPOC vivo |
| `footprint_live_state_{tf}` | `1h` / `4h` / `1D` | Estado explícito (`ACTIVE` / `AWAITING_TRADES`) |
| `footprint_live_start_ts_{tf}` / `footprint_live_end_ts_{tf}` | `1h` / `4h` / `1D` | Inicio / fin del bloque vivo (ms UTC) |
| `footprint_live_elapsed_s_{tf}` / `footprint_live_remaining_s_{tf}` | `1h` / `4h` / `1D` | Tiempo transcurrido / restante |
| `footprint_live_progress_pct_{tf}` | `1h` / `4h` / `1D` | Progreso del bloque vivo |
| `footprint_live_duration_s_{tf}` | `1h` / `4h` / `1D` | Duración total del timeframe en segundos |
| `footprint_live_total_buy_{tf}` / `footprint_live_total_sell_{tf}` | `1h` / `4h` / `1D` | Volumen agresivo acumulado buy/sell |
| `footprint_live_total_vol_{tf}` | `1h` / `4h` / `1D` | Volumen total vivo |
| `footprint_live_trade_count_{tf}` | `1h` / `4h` / `1D` | Cantidad total de trades contenidos en la barra viva |
| `footprint_live_last_trade_ts_{tf}` | `1h` / `4h` / `1D` | Timestamp del último trade visto (ms UTC) |
| `footprint_live_levels_{tf}` | `1h` / `4h` / `1D` | Cantidad de niveles de precio activos |

**Footprint current-VPOC live (todos los TFs):**

| Indicador | Timeframes | Descripción |
|-----------|------------|-------------|
| `footprint_vpoc_live_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | VPOC de la barra en curso |
| `footprint_poc_delta_live_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | Delta en el nivel VPOC de la barra en curso |

**Footprint cerrado (todos los TFs):**

| Indicador | Timeframes | Descripción |
|-----------|------------|-------------|
| `footprint_vpoc_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | VPOC del footprint cerrado |
| `footprint_vah_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | VAH del footprint cerrado |
| `footprint_val_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | VAL del footprint cerrado |
| `footprint_profile_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | Perfil completo buy/sell por nivel |
| `footprint_single_prints_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | Gaps (single prints) en el perfil |
| `footprint_poc_delta_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | Delta en el nivel VPOC de la barra cerrada |
| `footprint_high_vol_nodes_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | Niveles con >2× promedio de vol |
| `footprint_low_vol_nodes_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | Niveles con <0.5× promedio de vol |

**Naked VPOCs (expuestos por TF):**

| Indicador | Timeframes | Descripción |
|-----------|------------|-------------|
| `naked_vpoc_count_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | Conteo de naked VPOCs en TF |
| `naked_vpoc_nearest_above_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | Naked VPOC más cercano arriba del precio |
| `naked_vpoc_nearest_below_{tf}` | `5m` / `15m` / `1h` / `4h` / `1D` | Naked VPOC más cercano abajo del precio |

#### Cómo leer el panel live

El frontend muestra una sola barra viva con selector **1h / 4h / 1D**:

- **Header superior**
  - título `LIVE FOOTPRINT`
  - timeframe activo (`1h`, `4h`, `1D`)
  - ventana temporal `start → end` en formato `UTC`
- **Selector de timeframe**
  - `1h` con color de rol **Intradía-L**
  - `4h` con color de rol **Contexto/IA**
  - `1D` con color de rol **Macro/IA**
- **Barra de progreso**
  - progreso visual de la barra viva
  - tiempo **restante**
  - tiempo **transcurrido**
- **Métricas resumen**
  - `VPOC`
  - `Delta VPOC`
  - `Buy`
  - `Sell`
  - `Volumen`
  - `Niveles`
- **Tabla de niveles**
  - **Precio**
  - **Huella** (barra horizontal buy/sell)
  - **Buy / Sell / Δ** del nivel
  - subtítulo de cada nivel con `trade_count`
  - resaltado visual del nivel VPOC

#### Qué significa cada cosa que muestra el frontend

##### 1) Precio

Es el bin de precio del footprint. El sistema agrupa en **niveles de `$10`**:

```python
TICK_SIZE = 10.0
```

Ejemplo:

- trade en `95.432` → cae en bin `95.430`
- trade en `95.439` → mismo bin `95.430`
- trade en `95.441` → bin `95.440`

##### 2) Huella (barra horizontal)

La barra horizontal muestra, dentro de cada nivel:

- tramo **verde** = porcentaje buy aggressor
- tramo **rojo** = porcentaje sell aggressor

Además, el ancho relativo de la barra depende de `share_pct`, o sea, de cuánto pesa ese nivel dentro del volumen total de la barra viva.

Lectura práctica:

- barra ancha + verde dominante → nivel importante con presión compradora agresiva
- barra ancha + roja dominante → nivel importante con presión vendedora agresiva
- barra angosta → nivel de poco peso relativo en esa barra

##### 3) Buy / Sell / Δ

En la columna derecha el frontend muestra:

- buy volume del nivel
- sell volume del nivel
- delta del nivel

Con eso podés distinguir:

- aceptación con agresión compradora
- aceptación con agresión vendedora
- niveles neutros

##### 4) VPOC

Es el nivel con más volumen total dentro de la barra viva o cerrada.

En frontend:

- aparece en el resumen superior
- la fila del nivel VPOC se pinta con destaque amarillo

Uso práctico:

- si el VPOC migra hacia arriba entre barras, suele indicar aceptación más alta
- si el precio queda rechazado lejos del VPOC, puede sugerir desplazamiento poco aceptado

##### 5) Delta VPOC

Es el delta del nivel VPOC:

```text
buy_vol_vpoc - sell_vol_vpoc
```

Interpretación:

- positivo → en el nivel más negociado dominó agresión compradora
- negativo → en el nivel más negociado dominó agresión vendedora

##### 6) Estado live: `AWAITING_TRADES` vs `ACTIVE`

- `AWAITING_TRADES`:
  - el bloque ya está abierto
  - pero todavía no entró el primer trade de ese timeframe
- `ACTIVE`:
  - ya hay al menos un trade dentro de la barra viva

Esto es importante para no confundir:

- “no hay trades todavía”
- con “el sistema está roto”

##### 7) Timing (`start`, `end`, `elapsed`, `remaining`, `progress`)

Backend:

- publica `start_ts`, `end_ts`, `elapsed_s`, `remaining_s`, `progress_pct`

Frontend:

- usa `start_ts` y `end_ts` para interpolar visualmente el progreso con el reloj local del navegador (`Date.now()`) cuando esos timestamps están presentes
- si no tiene esos timestamps, usa los valores ya calculados por backend

Entonces, técnicamente:

- el **marco temporal** del bloque viene del backend/aggregator y está anclado a UTC
- pero la **animación del progreso live** puede reflejar una pequeña desviación si el reloj del navegador está desincronizado respecto al exchange

Eso normalmente no afecta la lectura operativa en `1h`, `4h`, `1D`, pero conviene documentarlo correctamente.

#### Ejemplos de uso

##### Ejemplo 1 — Absorción compradora en 1h

Supongamos una barra `1h` viva con:

- VPOC en `95.400`
- fuerte `buy_vol` en `95.390` y `95.400`
- precio no cae pese a agresión vendedora previa

Lectura:

- están absorbiendo ventas en una zona específica
- si además DOM muestra bids defendiendo y delta general deja de caer, puede ser setup de continuación o rebote

##### Ejemplo 2 — Rechazo vendedor en 4h

La barra `4h` muestra:

- varios niveles altos con dominancia roja
- VPOC alto pero precio cerrando por debajo
- `Delta VPOC` negativo

Lectura:

- hubo aceptación de volumen arriba, pero con dominio vendedor
- si coincide con VAH/VPOC/naked VPOC mayor, puede usarse como confirmación de short o de rechazo

##### Ejemplo 3 — Contexto macro en 1D

En `1D`, aunque el panel se vea más lento:

- podés observar dónde se construye la aceptación del día
- si el VPOC diario queda subiendo día a día, eso sugiere migración de valor hacia arriba
- si el día termina con muchas filas altas rojas pero el precio no cae, puede haber absorción institucional

#### Reglas prácticas de interpretación

- **No usar footprint solo** para disparar una entrada automática
- usarlo como:
  - confirmación
  - timing adicional
  - lectura de aceptación/rechazo
- combinar con:
  - `delta`
  - `CVD`
  - `DOM`
  - `VWAP / VAH / VAL`
  - `naked VPOCs`

Regla de oro:

> El footprint te dice **dónde se peleó el mercado dentro de la barra**.  
> El DOM te dice **si todavía queda liquidez defendiendo o soltando ese nivel**.

---

### 3.11 AggTradeOrderFlowExtras — VPIN, POI y Unfinished Auctions (Nautilus)

> **Estado:** módulo nuevo en el motor canónico Nautilus. Consume solo `aggTrades`; no depende de Depth/DOM ni de liquidaciones `forceOrder`.

Este actor agrega indicadores de Order Flow que eran huecos del benchmark OSS pero son viables con datos trade-by-trade:

- **VPIN (`vpin_*`)**: toxicidad de flujo informado mediante buckets de volumen fijo.
- **VPIN toxicity gate**: clasificación `LOW / NORMAL / HIGH / EXTREME` para bloquear condiciones mean-reversion cuando el flujo está tóxico.
- **POI (`poi_*`)**: Point of Imbalance trade-footprint por bins de `$10`.
- **Unfinished Auctions (`unfinished_auction_*`)**: extremos high/low de barra con volumen agresivo de ambos lados.

#### VPIN

El cálculo es volume-synchronized, no time-synchronized:

```text
V = 50 BTC por bucket
N = 50 buckets
VPIN = mean(abs(buy_vol_i - sell_vol_i) / V) sobre los últimos N buckets
```

Un trade que cruza el límite del bucket se divide de forma determinística entre el bucket que cierra y el que abre, conservando el mismo lado agresor. Durante warmup:

- `vpin_value` = `None` hasta completar 50 buckets.
- `vpin_percentile`, `vpin_toxicity_active`, `vpin_toxicity_level` = `None` hasta completar 100 buckets.

La toxicidad se clasifica por percentil:

| Nivel | Percentil |
|-------|-----------|
| `LOW` | `< 50` |
| `NORMAL` | `50–89` |
| `HIGH` | `90–98` |
| `EXTREME` | `>= 99` |

`vpin_toxicity_active` es `True` para `HIGH` o `EXTREME`.

#### POI — Point of Imbalance

POI usa la misma granularidad footprint de `$10` por nivel de precio, pero mantiene estado propio para no depender de `FootprintActor` ni de su orden de publicación.

Para cada barra cerrada por timeframe:

```text
dominant_vol = max(buy_vol, sell_vol) por nivel
threshold = 2.0 * median(dominant_volumes)
POI buy = buy_vol dominante y buy_vol > threshold
POI sell = sell_vol dominante y sell_vol > threshold
```

Publica hasta 20 zonas por lado, ordenadas de forma determinística por volumen dominante y precio.

#### Unfinished Auctions

La definición es **trade-footprint**, no DOM:

- `unfinished_auction_high_{tf}` es `True` si el bin del high de la barra tiene `buy_vol > 0` y `sell_vol > 0`.
- `unfinished_auction_low_{tf}` es `True` si el bin del low de la barra tiene `buy_vol > 0` y `sell_vol > 0`.

Esto indica actividad ejecutada de ambos lados en el extremo; no afirma nada sobre liquidez pasiva/resting book.

#### Contrato de fidelidad

- No usa `time.time()`, `time.monotonic()` ni `datetime.now()`.
- VPIN publica por cierre de bucket de volumen.
- POI/Unfinished Auctions publican por cierre de barra.
- Warmup publica `None`, nunca ceros o `False` fabricados.
- En YAML, `None` queda como condición no cumplida.

---

## 4. Módulo 3.2 — Profundidad (DepthModule)

El **DepthModule** analiza el orderbook pasivo, respondiendo: **¿Dónde está el dinero grande pasivo?** Es el módulo más directamente relacionado con la detección de paredes de liquidez, spoofing, y acumulación institucional.

> **Estado de portado a Nautilus (canónico) — leer antes de asumir cobertura:** el Módulo 3.2 está **PARCIALMENTE portado**. Existen como actores SCREENING-tier en `backend_nautilus/indicators/depth/`: **DOM** (`depth_actor.py`), **Walls** (`wall_actor.py`), **Stacking** (`stacking_actor.py`) y **Exhaustion** (`exhaustion_actor.py`) — Exhaustion ya está portado (no "en desarrollo"). **NO están portados** (siguen legacy-only, deuda técnica): **Spoofing, Pulling, Layering, LTHT, PassiveAbsorption, PayMovement, WallPersistence, Flipping**. Las descripciones de esta sección son de la implementación legacy (`backend/indicators/depth/`); para lo que sí corre en backtest/live Nautilus ver `docs/BACKTEST_INDICATOR_TIERS.md`.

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

### 4.3 PassiveLevelTracker — Muros Pasivos con Z-score MAD

#### Concepto

El **PassiveLevelTracker** detecta niveles del orderbook con cantidad estadísticamente anómala
que han permanecido activos de forma **continua durante al menos 30 segundos**. Es complementario
al `WallDetector` (no lo reemplaza):

| Componente | Umbral | Anti-spoofing | Algoritmo |
|-----------|--------|---------------|-----------|
| `WallDetector` | Absoluto (≥5 BTC) + sigma estático | No | mean + 2σ |
| `PassiveLevelTracker` | Z-score MAD dinámico (z ≥ 2.0) | Sí (30s) | MAD robusto **por banda de distancia** (v5) |

#### Algoritmo — Z-score MAD

```
Para cada lado (bid / ask) por separado:

  1. Agrupar niveles raw en buckets de precio fijo:
       bucket_price = round(price / bucket_size) * bucket_size
       Solo niveles dentro de [mid × (1 - window_pct/100), mid × (1 + window_pct/100)]
       Sumar qty de niveles raw que caigan en el mismo bucket

  2. Agrupar buckets por BANDA de distancia al precio (v5):
       TIGHT  → 1 banda  [0, 1%]
       MEDIUM → 2 bandas [0, 1%], [1%, 3%]
       WIDE   → 3 bandas [0, 1%], [1%, 3%], [3%, 10%]
     Cada banda computa su z-score independiente — walls lejanos no se aplastan
     por la masa de market making cerca del precio. Si una banda tiene <2 buckets
     activos (esparsa), sus buckets caen en fallback a stats globales del lado.

  3. Calcular z-score MAD (por banda o global si esparsa):
       mediana = mediana(qtys de buckets en la banda)
       MAD     = mediana(|qty - mediana| para cada bucket)
       sigma_eq = 1.4826 × MAD
       z(bucket) = (qty - mediana) / max(sigma_eq, 0.01)

  3. Candidatos: buckets con z ≥ 2.0
```

El MAD (Median Absolute Deviation) es robusto a outliers — los propios walls no distorsionan
el umbral, a diferencia de mean+std. Se calcula **por lado** porque la asimetría bid/ask
es estructuralmente real en mercados de futuros.

#### Los 3 presets

| Preset | Bucket | Ventana    | Default | Para qué                                              |
|--------|--------|------------|---------|-------------------------------------------------------|
| TIGHT  | $50    | ±1% mid    | No      | Micro-walls cerca del precio (alta resolución)        |
| MEDIUM | $100   | ±3% mid    | Sí      | Walls intradía — zona operativa típica                |
| WIDE   | $250   | ±10% mid   | No      | Análisis de profundidad institucional (v4: era ±5%)   |

El usuario elige el preset desde la UI; se persiste en localStorage y cambia en runtime sin restart.
**v4:** al cambiar preset, todos los buckets se limpian (`clear()` completo) porque el bucketing
distinto invalida las keys existentes. El repoblado es inmediato vía fetch REST del frontend.

#### Persistencia, Anti-spoofing y Tracked Walls (v2)

**Flujo de tracking:**

1. `first_seen` empieza a contar desde el primer ciclo donde el bucket tiene z ≥ 2.0.
2. Si el bucket desaparece por < 3s y reaparece, `first_seen` se reutiliza (anti-flicker).
3. Si desaparece por ≥ 3s, `first_seen` se resetea al momento de reaparición.
4. Cuando un bucket cumple `z ≥ 2.0` Y `now - first_seen ≥ 30s`, pasa a estado **TRACKED**.
5. Un bucket TRACKED permanece visible aunque su z-score baje momentáneamente.

**Eliminación de buckets TRACKED:**

| Condición | Umbral |
|-----------|--------|
| `qty = 0` de forma continua | > 90 segundos (`TRACKED_MAX_ABSENCE_S = 90s`) — Opción B |
| `qty < 20% del peak_qty` | > 3 minutos (`TRACKED_MAX_REDUCED_S = 180s`) |

Si qty se recupera antes del timeout, el contador se resetea y el wall permanece.

**Buckets no TRACKED:** limpieza original — `STALE_BUCKET_TTL = 60s` si `qty = 0`.

#### Peak Decay (v4) — `PEAK_DECAY_AFTER_S = 14400`

`peak_qty` solo crece en circunstancias normales. Para evitar "peaks fantasma" (peaks medidos
hace horas que distorsionan `pct_remaining`), se introduce decay suave:

- Nuevo campo `peak_seen_at`: timestamp del ÚLTIMO ciclo en que `qty > peak_qty`.
- Solo se actualiza cuando el peak CRECE — no en cada ciclo.
- Después de 4h sin crecer: `peak_qty = max(qty * 1.5, qty)`.
- Suave y reversible: si la qty sube de nuevo, el peak crece normalmente.

El campo `peak_age_seconds` se serializa en el payload WS/REST (tiempo desde `peak_seen_at`).

#### Indicadores que Produce (8 keys, sin sufijo `_{tf}`)

| Key | Tipo | Descripción |
|-----|------|-------------|
| `passive_wall_zscore_bid` | float | Z-score del muro bid más fuerte activo (0.0 si ninguno) |
| `passive_wall_zscore_ask` | float | Z-score del muro ask más fuerte activo (0.0 si ninguno) |
| `passive_wall_persistence_bid_h` | float | Persistencia del muro bid top en horas (0.0 si ninguno) |
| `passive_wall_persistence_ask_h` | float | Persistencia del muro ask top en horas (0.0 si ninguno) |
| `passive_wall_price_bid` | float | Precio del muro bid top (0.0 si ninguno) |
| `passive_wall_price_ask` | float | Precio del muro ask top (0.0 si ninguno) |
| `passive_wall_count_bid` | int | Cantidad de niveles bid con z ≥ 2.0 activos |
| `passive_wall_count_ask` | int | Cantidad de niveles ask con z ≥ 2.0 activos |

Publicadas cada ciclo del IndicatorScheduler (2s). Publican 0.0 cuando no hay muros elegibles
(nunca ausentes del registry — SCN-9 del spec).

#### Uso en estrategias YAML

```yaml
# Sin 'timeframe:' — no tiene sufijo _{tf}
required_conditions:
  - indicator: "passive_wall_zscore_bid"
    condition: ">="
    value: 3.0

optional_conditions:
  - indicator: "passive_wall_persistence_bid_h"
    condition: ">="
    value: 1.0
    weight: 1
```

#### Diferencia con WallDetector

| Aspecto | WallDetector | PassiveLevelTracker |
|---------|-------------|---------------------|
| Objetivo | Detectar qty anómala instantánea | Detectar muros persistentes y confirmados |
| Umbral | Absoluto (5 BTC) + sigma estático | Z-score MAD dinámico por ventana |
| Anti-spoofing | No (reporta inmediato) | Sí (30s de persistencia continua) |
| Preset | Sin ventana (todo el libro) | 3 ventanas: ±1% / ±3% / ±10% |
| Backtesting | Disponible (Módulo 3.2 full) | No (live only) |
| Indicadores en YAML | `bid_wall_count`, `nearest_bid_wall` | `passive_wall_zscore_bid`, etc. |

Son complementarios: `WallDetector` responde rápido a cualquier wall; `PassiveLevelTracker`
confirma muros longevos dentro de una ventana de precio operativa.

#### Restauración SQLite al arranque

Al iniciar el backend, el tracker consulta `depth_history.db` (14 días, grid 30s) para
reconstruir `first_seen` de muros que ya estaban activos antes del restart. La query usa
`idx_snapshots_timestamp` e `idx_levels_snapshot`. Mínimo 5 apariciones para reconstruir
(evita inflar `first_seen` con apariciones efímeras).

#### Arquitectura de integración

```
BookTracker (CORE)
    │
    ├──→ WallDetector.on_book_changes()       (existente)
    └──→ PassiveLevelTracker.on_book_changes() (nuevo)
              │
              └──→ DepthModule._publish_indicators()
                        │
                        └──→ IndicatorRegistry.set("passive_wall_*")
```

No hereda `BaseIndicatorModule` — sigue el patrón de `WallDetector` (sub-componente del módulo Depth).

---

### 4.4 SpoofingDetector — Detección de Spoofing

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

### 4.5 StackingDetector — Acumulación de Órdenes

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

**Sat on Bid** es stacking concentrado muy cerca del precio actual (≤$50; `abs(price − current) <= 50` en `stacking.py`, `SAT_ON_RANGE = 50.0` en `stacking_actor.py`):

```
Sat on Bid: Stacking bid con zona cerca del precio (≤$50)
→ Comprador institucional grande protegiendo su posición larga

Sat on Offer: Stacking ask con zona cerca del precio (≤$50)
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
| `refreshing_active` | Booleano: refreshing detectado — **LEGACY-only**. El actor canónico (`stacking_actor.py`) mantiene las keys `refreshing_*` en `None` por **decisión de diseño bloqueada** ([ADR-0011](../docs/ADR/ADR-0011-refreshing-keys-none.md)), NO por un port pendiente: requieren correlación `EXECUTION` **por precio exacto** contra el stream de trades, pero la fuente es un bucket de $100 a 1 Hz; además la "verdad" legacy no es reproducible (usa `time.time()` wall-clock y hard-codea `side="bid"`). Se desbloquea sólo con replay de L2 crudo (Phase 5), re-autorado sobre sim-time |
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

### 4.6 PullingDetector — Retiro de Liquidity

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

### 4.7 LTHTClassifier — Clasificación Temporal de Walls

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

### 4.8 LayeringDetector — Detección de Layering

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

### 4.9 ExhaustionDetector — Zonas de Baja Liquidity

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

### 4.10 PassiveAbsorptionDetector — Absorción Pasiva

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

**Sat on Bid** es absorción pasiva sostenida en el bid. Es una de las señales más fuertes de acumulación institucional.

> **Nota (verificado en `absorption_passive.py`):** a diferencia del *sat on* del **StackingDetector** (que sí usa un umbral de distancia ≤$50 del precio), el *sat on* de **PassiveAbsorption** NO aplica un gate de distancia en $. Los flags `sat_on_bid`/`sat_on_offer` se activan cuando existe **al menos un nivel absorbiendo** (`is_absorbing()`) del lado correspondiente dentro de `ABSORPTION_WINDOW` (30s); no hay comparación `<$100`.

#### Indicadores que Produce

| Indicador | Descripción |
|-----------|-------------|
| `passive_absorption_active` | Booleano: absorción pasiva activa |
| `sat_on_bid` | Booleano: existe ≥1 nivel bid absorbiendo (sin gate de distancia en $) |
| `sat_on_offer` | Booleano: existe ≥1 nivel ask absorbiendo (sin gate de distancia en $) |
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

### 4.11 FlippingDetector — Cambio del Lado Dominante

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

### 4.12 PayMovementDetector — Movimientos Rápidos

#### Concepto

Un **paid move** es un movimiento de precio que atraviesa múltiples niveles con relativa facilidad, indicando que el camino está "pagado" ( liquidity proporcionada por el agresor):

```
Precio atraviesa $70,400 → $70,500 con 45 BTC de volumen en 30 segundos
→ Paid move detected
→ El participante grande "pagó" por atravesar esos niveles
```

### 4.13 OBDepthCalculator — Liquidez por bandas (1/2/5/10%)

Calcula la liquidez pasiva acumulada dentro de ±1%, ±2%, ±5% y ±10% del
`mid_price` en UNA pasada por lado sobre el libro live completo (los dicts
`bids`/`asks` que llegan desde el `BookTracker`, alimentados por los diffs WS
`depth@100ms`). El antiguo snapshot REST `limit=1000` fue retirado: en BTCUSDT
llega solo a ~0.25-0.30% del precio, así que truncaba 5%/10% (mostraba una
cantidad falsa y arrastraba el ratio y `ob_depth_pressure`).

**Cobertura (honestidad de banda):** una banda solo se publica si se cumplen
AMBAS condiciones: (a) **time-gate** desde el último seed/swap del libro —
1%/2%: 5 min; 5%: 30 min; 10%: 60 min — y (b) el **reach check**: al menos
`MIN_LEVELS_BEYOND_EDGE = 2` niveles en cada lado más allá del borde de la
banda (un único nivel perdido lejano no alcanza). El time-gate usa el
`timestamp` de evento del exchange, nunca wall-clock. `DepthModule` sigue la
`generation` aditiva que viaja en el snapshot (`DOMProcessor.copy_book_raw` /
`materialize_snapshot`): cualquier cambio de generación (swap/reseed o
invalidación) cuenta como seed nuevo (conservador); sin la clave `generation`
la edad cuenta desde el primer snapshot visto; timestamps fuera de orden no
retroceden la edad. Mientras una banda no está cubierta,
`ob_depth_bid_*`, `ob_depth_ask_*`, `ob_depth_ratio_*` y
`ob_depth_total_*` son `None`, y `ob_depth_pressure` es `None` (la UI muestra
`—` con tooltip "libro incompleto, se está rellenando").

**Por qué el time-gate (medido en el reseed real 2026-12-23 02:55:34 UTC):**
el reach solo no alcanza — segundos después del seed el libro ya tiene niveles
lejanos pero publica ~mitad de la profundidad real. Ratio live/Binance
(`bookDepth`) del lado bid/ask, en minutos desde el seed:

| min | 1% | 2% | 5% |
|----:|----|----|----|
| 0.2 | 0.65 / 0.48 | 0.52 / 0.49 | 0.48 / 0.44 |
| 1 | 0.88 / 0.69 | 0.70 / 0.70 | 0.64 / 0.62 |
| 2 | 0.99 / 0.79 | 0.85 / 0.82 | 0.77 / 0.74 |
| 5 | 0.97 / 0.95 | 0.99 / 0.97 | 0.96 / 0.89 |
| 10 | 1.01 / 0.95 | 0.99 / 0.98 | 0.96 / 0.92 |
| 30 | 1.00 / 1.02 | 1.00 / 1.00 | 0.97 / 0.96 |
| 60 | 1.03 / 1.00 | 1.00 / 0.99 | 0.97 / 0.97 |

**Qué significa 10%:** Binance publica referencias de profundidad solo hasta 5%
(no hay endpoint/banda de referencia oficial más allá). El 10% es una lectura
honesta del mismo libro live, no una banda validada contra referencia oficial;
se le aplica un time-gate conservador de 60 min y, si el libro no la alcanza,
queda `None`.

`DepthModule` publica estos valores cada ~500 ms y toca la fuente de freshness
`ob_depth` con el timestamp del evento depth live; ya no existe el poller REST
de 30 s ni la clave `ob_depth` en `GET /api/health/pollers`. Si el libro live
queda inválido (gap de secuencia o pérdida de transporte), el scheduler
consulta la validez read-only en su ciclo de cómputo, limpia las 17 keys a
`None` (sin tocar freshness) y descarta snapshots encolados previos a la
invalidación; las bandas vuelven solo tras un nuevo seed que cumpla age y
reach.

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
| `ob_depth_bid/ask/ratio/total_{1,2,5,10}pct` | depth | float/None | Liquidez a ±1/2/5/10% del mid, calculada del libro live; `None` si la banda no está cubierta |
| `ob_depth_pressure` | depth | str/None | `BID_HEAVY`/`ASK_HEAVY`/`BALANCED` según ratio 5%; `None` si 5% no está cubierto |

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

**WARNING 2: Depth Module en el motor Legacy solo disponible en modo `full`**

En el **motor Legacy** (`backend/`), los indicadores de profundidad (walls, spoofing, stacking, sat_on_bid, etc.) **NO están disponibles** en backtest modo `fast` o `precise`. Solo están disponibles cuando hay datos de `depth_snapshots` (DepthHFRecorder).

En el **motor Nautilus** (canónico) la situación es distinta: DOM/Walls/Stacking/Exhaustion SÍ corren como actores SCREENING-tier (`backend_nautilus/indicators/depth/`); Spoofing/Pulling/Layering/LTHT/PassiveAbsorption/PayMovement/WallPersistence/Flipping siguen sin portar. Ver la nota de portado al inicio de §4 y `docs/BACKTEST_INDICATOR_TIERS.md`.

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
| DepthModule 3.2 | ✅ Estável (Legacy: solo en `full`) | Media |
| BookTracker | ✅ Estável | Alta |
| Absorption, Sweep, Trapped | ✅ Estável | Alta |
| Wall, Spoofing, Stacking | ✅ Estável | Media |
| LTHT, Layering | ✅ Estável | Media |
| Exhaustion | ✅ Estável (portado a Nautilus, SCREENING-tier) | Media |
| Flipping | ⚠️ En desarrollo (legacy-only, sin portar) | Baja (pocos users) |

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
