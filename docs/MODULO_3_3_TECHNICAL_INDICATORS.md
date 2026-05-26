# Módulo 3.3 — Indicadores Técnicos Nativos de NautilusTrader

**Estado:** Implementado (`backend_nautilus/indicators/technical/`)
**Actor:** `TechnicalIndicatorsActor`
**Integración:** `engine_runner.py` Actor #19

---

## Resumen

El Módulo 3.3 expone los indicadores técnicos built-in de NautilusTrader como keys del `RegistryAdapter`, haciéndolos disponibles automáticamente en YAMLs de estrategias y en el catálogo del LLM Generator.

La implementación es un único `TechnicalIndicatorsActor` que:
- Suscribe a bar closes de los 5 timeframes (5m, 15m, 1h, 4h, 1D).
- Actualiza todos los indicadores en cada cierre de barra.
- Publica 23 keys por TF = **115 registry entries** total.
- No usa wall-clock en ningún punto (fidelity compliant).

---

## Indicadores Expuestos

### Volatilidad

| Indicador | Clase Nautilus | Params | Keys |
|---|---|---|---|
| ATR | `AverageTrueRange` | period=14 | `atr_{tf}` |
| Bollinger Bands | `BollingerBands` | period=20, k=2.0 | `bb_{tf}_upper`, `bb_{tf}_middle`, `bb_{tf}_lower`, `bb_{tf}_width` |
| Donchian Channel | `DonchianChannel` | period=20 | `donchian_{tf}_upper`, `donchian_{tf}_middle`, `donchian_{tf}_lower` |
| Keltner Channel | `KeltnerChannel` | period=20, k=2.0 | `keltner_{tf}_upper`, `keltner_{tf}_middle`, `keltner_{tf}_lower` |

### Momentum

| Indicador | Clase Nautilus | Params | Keys |
|---|---|---|---|
| RSI | `RelativeStrengthIndex` | period=14 | `rsi_{tf}` |
| Stochastics | `Stochastics` | k_period=14, d_period=3 | `stoch_{tf}_k`, `stoch_{tf}_d` |
| Rate of Change | `RateOfChange` | period=14 | `roc_{tf}` |
| MACD Line | `MovingAverageConvergenceDivergence` | fast=12, slow=26 | `macd_{tf}` |

### Tendencia / Medias Móviles

| Indicador | Clase Nautilus | Params | Keys |
|---|---|---|---|
| EMA | `ExponentialMovingAverage` | period=20 | `ema_{tf}_20` |
| EMA | `ExponentialMovingAverage` | period=50 | `ema_{tf}_50` |
| EMA | `ExponentialMovingAverage` | period=200 | `ema_{tf}_200` |
| SMA | `SimpleMovingAverage` | period=50 | `sma_{tf}_50` |
| WMA | `WeightedMovingAverage` | period=20 | `wma_{tf}_20` |
| DMI | `DirectionalMovement` | period=14 | `dmi_plus_{tf}`, `dmi_minus_{tf}` |

### Lista completa de keys por TF

Reemplazar `{tf}` con `5m`, `15m`, `1h`, `4h`, o `1D`:

```
atr_{tf}
bb_{tf}_upper
bb_{tf}_middle
bb_{tf}_lower
bb_{tf}_width
donchian_{tf}_upper
donchian_{tf}_middle
donchian_{tf}_lower
keltner_{tf}_upper
keltner_{tf}_middle
keltner_{tf}_lower
rsi_{tf}
stoch_{tf}_k
stoch_{tf}_d
roc_{tf}
macd_{tf}
ema_{tf}_20
ema_{tf}_50
ema_{tf}_200
sma_{tf}_50
wma_{tf}_20
dmi_plus_{tf}
dmi_minus_{tf}
```

---

## Limitaciones Conocidas

### RSI: escala [0, 100] (normalizado desde Nautilus [0, 1])
Nautilus implementa RSI con `_rsi_max = 1`, produciendo valores en [0, 1]. El actor escala automáticamente ×100 para que `rsi_{tf}` esté en [0, 100] como el RSI tradicional. Ejemplo: `rsi_5m: 55.3` es equivalente al RSI clásico de 55.3.

### ROC: fracción (no porcentaje)
`roc_{tf}` es la tasa de cambio como fracción: `roc = (close - close_N) / close_N`. Un valor de `0.002` significa +0.2%. En YAMLs usar `value: 0.005` para "0.5% de movimiento".

### MACD: solo la línea MACD
`MovingAverageConvergenceDivergence` en NautilusTrader 1.227.0 expone únicamente `value` (diferencia entre EMA rápida y EMA lenta). No hay línea de señal ni histograma separados. La key `macd_{tf}` representa la MACD line (EMA12 − EMA26).

Si necesitás señal + histograma, implementarlo como indicador custom (pendiente Módulo 3.3.1).

### DMI: sin ADX
`DirectionalMovement` de Nautilus expone `pos` (DI+) y `neg` (DI−) pero no ADX. El atributo `.value` de esta clase es siempre 0.0 en esta versión. Las keys son `dmi_plus_{tf}` y `dmi_minus_{tf}`.

### Warmup natural (sin kline seeding)
Los indicadores se inicializan a medida que acumulan suficientes barras durante el replay:

| Indicador | Barras necesarias |
|---|---|
| ATR, RSI, Stoch, Donchian, ROC | 14–20 barras |
| BB, EMA-20, WMA-20, Keltner | 20 barras |
| SMA-50, EMA-50, DMI | 50 barras |
| EMA-200 | 200 barras |
| MACD (EMA12+EMA26) | 26 barras |

Para backtest de 1 día en modo `precise` (5m bars): EMA-200 necesita 200×5m ≈ 16.6h de warmup anterior al período analizado.
Recomendación: usar un warmup de al menos 14 días (suficiente para todos los indicadores en cualquier TF).

---

## Uso en YAMLs de Estrategia

Los indicadores están disponibles con nombre completo (sin campo `timeframe`):

```yaml
required_conditions:
  - indicator: rsi_5m
    operator: "<"
    value: 30.0

  - indicator: ema_5m_20
    operator: ">"
    ref_indicator: ema_5m_50

  - indicator: bb_5m_width
    operator: ">"
    value: 0.02

optional_conditions:
  - indicator: stoch_5m_k
    operator: "<"
    value: 20.0

  - indicator: macd_1h
    operator: ">"
    value: 0.0
    description: "MACD bullish in 1h"

  - indicator: atr_4h
    operator: ">"
    value: 500.0
    description: "High volatility in 4h"
```

---

## Arquitectura

```
TechnicalIndicatorsActor (Actor #19 en engine_runner.py)
├── on_start() — subscribe to 5 BarTypes (5m/15m/1h/4h/1D)
├── on_bar(bar)
│   ├── _update_indicators(ind, bar) — feed all 13 Nautilus indicators
│   └── _publish(ind, tf) — write 23 keys to RegistryAdapter
└── expected_keys(tf) — static list for tests/introspection
```

El actor es **bar-only** — no está en `actors_tick`, solo en `actors_with_bar`. No se ejecuta por trade tick, solo por bar close.

---

## Tests

`backend_nautilus/tests/test_technical_indicators.py` — 13 tests:

| Test | Verifica |
|---|---|
| `test_smoke_instantiate` | Actor instancia sin error |
| `test_expected_keys_helper` | `expected_keys()` retorna 23 keys por TF |
| `test_smoke_bar_update_publishes` | Después de 220 barras, las keys aparecen en el registry |
| `test_sanity_rsi_range` | RSI ∈ [0, 100] |
| `test_sanity_bb_order` | BB upper ≥ middle ≥ lower |
| `test_sanity_ema_convergence` | EMA-20 converge a precio flat |
| `test_sanity_atr_positive` | ATR ≥ 0 |
| `test_sanity_stochastics_range` | Stoch K, D ∈ [0, 100] |
| `test_sanity_donchian_order` | Donchian upper ≥ middle ≥ lower |
| `test_sanity_keltner_order` | Keltner upper ≥ middle ≥ lower |
| `test_multiple_tfs_independent` | 5m y 1h se actualizan independientemente |
| `test_no_wallclock_in_on_bar` | Procesamiento con timestamp futuro (2099) sin error |
| `test_registry_keys_all_tfs` | Los 5 TFs publican keys después de 30 barras |

```bash
"C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe" \
    -m pytest backend_nautilus/tests/test_technical_indicators.py -v
```

---

## Archivos

| Archivo | Descripción |
|---|---|
| `backend_nautilus/indicators/technical/__init__.py` | Init del módulo |
| `backend_nautilus/indicators/technical/technical_actor.py` | Actor principal (350 LOC) |
| `backend_nautilus/tests/test_technical_indicators.py` | 13 tests |
| `backend_nautilus/backtest/engine_runner.py` | Wiring del Actor #19 |
| `docs/MODULO_3_3_TECHNICAL_INDICATORS.md` | Este documento |
