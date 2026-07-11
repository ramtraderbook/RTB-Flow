# Módulo 3.3 — Indicadores Técnicos Nativos de NautilusTrader

**Estado:** Implementado (`backend_nautilus/indicators/technical/`)
**Actor:** `TechnicalIndicatorsActor`
**Integración:** `engine_runner.py` Actor #20

---

## Resumen

El Módulo 3.3 expone los indicadores técnicos built-in de NautilusTrader como keys del `RegistryAdapter`, haciéndolos disponibles automáticamente en YAMLs de estrategias y en el catálogo del LLM Generator.

La implementación es un único `TechnicalIndicatorsActor` que:
- Suscribe a bar closes de los 5 timeframes (5m, 15m, 1h, 4h, 1D).
- Actualiza todos los indicadores en cada cierre de barra.
- Publica 30 keys por TF = **150 registry entries** total (26 originales +
  `bb_{tf}_pctb`, `macd_cross_{tf}`, `stoch_cross_{tf}`, `ema_20_50_cross_{tf}`).
- No usa wall-clock en ningún punto (fidelity compliant).

---

## Indicadores Expuestos

### Volatilidad

| Indicador | Clase Nautilus | Params | Keys |
|---|---|---|---|
| ATR | `AverageTrueRange` | period=14, `ma_type=WILDER` | `atr_{tf}` |
| Bollinger Bands | `BollingerBands` | period=20, k=2.0 | `bb_{tf}_upper`, `bb_{tf}_middle`, `bb_{tf}_lower`, `bb_{tf}_width`, `bb_{tf}_pctb` |
| Donchian Channel | `DonchianChannel` | period=20 | `donchian_{tf}_upper`, `donchian_{tf}_middle`, `donchian_{tf}_lower` |
| Keltner Channel | `KeltnerChannel` | period=20, k=2.0, `ma_type_atr=WILDER` | `keltner_{tf}_upper`, `keltner_{tf}_middle`, `keltner_{tf}_lower` |

### Momentum

| Indicador | Clase Nautilus | Params | Keys |
|---|---|---|---|
| RSI | `RelativeStrengthIndex` | period=14, `ma_type=WILDER` | `rsi_{tf}` |
| Stochastics | `Stochastics` | k_period=14, d_period=3 | `stoch_{tf}_k`, `stoch_{tf}_d` |
| Rate of Change | `RateOfChange` | period=14 | `roc_{tf}` |
| MACD Line | `MovingAverageConvergenceDivergence` | fast=12, slow=26 | `macd_{tf}` |
| MACD Signal | `ExponentialMovingAverage` (de la MACD line) | signal=9 | `macd_signal_{tf}`, `macd_hist_{tf}` |
| MACD Cross | derivado (sign flip macd vs macd_signal) | one-bar flag | `macd_cross_{tf}` (+1.0 up / −1.0 down / 0.0 no cross) |
| Stoch Cross | derivado (sign flip stoch_k vs stoch_d) | one-bar flag | `stoch_cross_{tf}` (+1.0 up / −1.0 down / 0.0 no cross) |

### Tendencia / Medias Móviles

| Indicador | Clase Nautilus | Params | Keys |
|---|---|---|---|
| EMA | `ExponentialMovingAverage` | period=20 | `ema_{tf}_20` |
| EMA | `ExponentialMovingAverage` | period=50 | `ema_{tf}_50` |
| EMA | `ExponentialMovingAverage` | period=200 | `ema_{tf}_200` |
| SMA | `SimpleMovingAverage` | period=50 | `sma_{tf}_50` |
| WMA | `WeightedMovingAverage` | period=20 | `wma_{tf}_20` |
| DMI | `DirectionalMovement` | period=14, `ma_type=WILDER` | `dmi_plus_{tf}`, `dmi_minus_{tf}` (DI% 0–100) |
| ADX | `_WilderAdx` (hand-rolled) | period=14 | `adx_{tf}` (0–100) |
| EMA 20/50 Cross | derivado (sign flip ema_20 vs ema_50) | one-bar flag | `ema_20_50_cross_{tf}` (+1.0 up / −1.0 down / 0.0 no cross) |

### Lista completa de keys por TF

Reemplazar `{tf}` con `5m`, `15m`, `1h`, `4h`, o `1D`:

```
atr_{tf}
bb_{tf}_upper
bb_{tf}_middle
bb_{tf}_lower
bb_{tf}_width
bb_{tf}_pctb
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
macd_signal_{tf}
macd_hist_{tf}
ema_{tf}_20
ema_{tf}_50
ema_{tf}_200
sma_{tf}_50
wma_{tf}_20
dmi_plus_{tf}
dmi_minus_{tf}
adx_{tf}
macd_cross_{tf}
stoch_cross_{tf}
ema_20_50_cross_{tf}
```

---

## Limitaciones Conocidas

### Convención Wilder (alineado con TradingView)
ATR, RSI, el ATR interno de Keltner y el suavizado del DMI usan `ma_type=WILDER`
(RMA de Wilder, α=1/período). Esta es la convención clásica/TradingView. Los
defaults de Nautilus NO son Wilder (ATR default = SMA-of-TR; RSI default =
EXPONENTIAL, que difiere ~7 puntos del RSI clásico), por eso se fuerzan
explícitamente. Si comparás contra TradingView, estos valores deben coincidir
(salvo el sesgo de warmup — ver abajo).

### RSI: escala [0, 100] (normalizado desde Nautilus [0, 1])
Nautilus implementa RSI con `_rsi_max = 1`, produciendo valores en [0, 1]. El actor escala automáticamente ×100 para que `rsi_{tf}` esté en [0, 100] como el RSI tradicional. Ejemplo: `rsi_5m: 55.3` es equivalente al RSI clásico (Wilder) de 55.3.

### ROC: fracción (no porcentaje)
`roc_{tf}` es la tasa de cambio como fracción: `roc = (close - close_N) / close_N`. Un valor de `0.002` significa +0.2%. En YAMLs usar `value: 0.005` para "0.5% de movimiento".

### MACD: línea + señal + histograma
`MovingAverageConvergenceDivergence` en NautilusTrader 1.227.0 expone únicamente `value`
(diferencia entre EMA rápida y EMA lenta) — la MACD line (`macd_{tf}` = EMA12 − EMA26).
La línea de señal y el histograma se construyen a mano: `macd_signal_{tf}` es un
`ExponentialMovingAverage(9)` alimentado con el valor de la MACD line, y
`macd_hist_{tf} = macd − macd_signal`. La signal EMA se siembra desde el PRIMER valor
inicializado de la MACD line (streaming estándar, no una pre-historia completa) — es
bit-idéntico en backtest y live, así que la fidelity se mantiene. `macd_signal_{tf}` /
`macd_hist_{tf}` se publican solo una vez inicializada la signal EMA (9 muestras de la
MACD line tras la inicialización de la propia MACD line).

### DMI: DI% canónico (0–100) + ADX hand-rolled
`DirectionalMovement` de Nautilus expone `pos` / `neg` como ±DM suavizado (Wilder)
en UNIDADES DE PRECIO, no como DI%. El actor publica el **DI% canónico**:
`dmi_plus_{tf} = 100 · Wilder(+DM) / ATR_wilder(14)` y análogo para `dmi_minus_{tf}`,
usando el ATR Wilder del mismo período — quedan en [0, 100] como en TradingView.
Se publican solo cuando el ATR Wilder está inicializado y es estrictamente positivo
(guarda la división; si no, la key queda ausente/None).

NautilusTrader NO tiene un ADX built-in, así que se implementa a mano (`_WilderAdx`):
`DX = 100 · |DI+ − DI-| / (DI+ + DI-)` y `adx_{tf} = RMA_Wilder(DX, 14)`. La
normalización por ATR de DI± se CANCELA dentro de DX, por lo que el ADX se alimenta
directo con `dmi.pos` / `dmi.neg` (`DX = 100 · |pos − neg| / (pos + neg)`) — más limpio
numéricamente y sin dependencia de `atr > 0`. Siembra clásica de Wilder: el primer ADX es
el promedio simple de los primeros 14 valores de DX; luego RMA. Rango [0, 100]; se publica
solo una vez inicializado (nunca un `0.0` fabricado durante el warmup). Guarda flat: si
`pos + neg == 0` entonces `DX = 0.0` (convención TradingView).

### Warmup natural (sin kline seeding)
Los indicadores se inicializan a medida que acumulan suficientes barras durante el replay:

| Indicador | Barras necesarias |
|---|---|
| ATR, RSI, Stoch, Donchian, ROC, DMI | 14–20 barras |
| BB, EMA-20, WMA-20, Keltner | 20 barras |
| SMA-50, EMA-50 | 50 barras |
| EMA-200 | 200 barras |
| MACD (EMA12+EMA26) | 26 barras |
| MACD signal / hist (EMA9 de la MACD line) | ~34 barras (26 + 9 − 1) |
| ADX (Wilder, DMI + 14 muestras de DX) | ~28 barras (14 + 14) |

El warmup NO es un número único: depende del TF y del período del indicador.
La barra necesaria se traduce a días-equivalente distintos por TF. Regla:
`días ≈ período_barras × duración_TF`.

| Key | Barras | Días-equivalente (para inicializar) |
|---|---|---|
| ATR/RSI/Stoch/ROC/Donchian/DMI ({tf}) | 14–20 | 5m ≈ 1–2h · 1h ≈ 1d · 4h ≈ 3d · 1D ≈ 20d |
| BB / EMA-20 / WMA-20 / Keltner ({tf}) | 20 | 5m ≈ 1.7h · 1h ≈ 20h · 4h ≈ 3.3d · 1D ≈ 20d |
| MACD (EMA12+EMA26) ({tf}) | 26 | 5m ≈ 2.2h · 1h ≈ 26h · 4h ≈ 4.3d · 1D ≈ 26d |
| SMA-50 / EMA-50 ({tf}) | 50 | 5m ≈ 4.2h · 1h ≈ 2d · 4h ≈ 8.3d · **1D ≈ 50 días** |
| EMA-200 ({tf}) | 200 | 5m ≈ 16.6h · 1h ≈ 8.3d · **4h ≈ 33 días** · **1D ≈ 200 días** |

**Key genuinamente inalcanzable — OMITIDA del catálogo** (publica `None` salvo en
ventanas de ~200+ días, impráctica):

- `ema_1D_200` — necesita ~200 días.

**Keys de warmup largo pero ALCANZABLES en ventanas de varios meses** — advertidas
en el catálogo con un caveat explícito (el repo tiene ~516 días contiguos, así que
un Replay Nautilus de 2–6 meses las inicializa y converge):

- `ema_4h_200` — necesita ~33 días de ventana.
- `sma_1D_50`, `ema_1D_50` — necesitan ~50 días de ventana.

**`initialized` ≠ convergido.** Los indicadores EMA/Wilder/MACD siembran su
estado desde el PRIMER valor, así que los primeros ~3–5× período valores
publicados como "válidos" están sesgados-temprano (arranque frío). Para una
lectura fiel, descartá ese buffer de convergencia al principio de la ventana:
tratá los primeros ~3–5× período barras como calentamiento, no como señal.

Recomendación práctica: el warmup se dimensiona por el indicador MÁS LENTO que
la estrategia realmente usa. Para MAs largas en TFs altos (1D EMA-200 ≈ 200
días) simplemente no las backtestees en ventanas cortas — elegí otro TF/período.

### %B (`bb_{tf}_pctb`)
`bb_{tf}_pctb = (close − lower) / (upper − lower)`, posición del close dentro
de la banda en [0, 1] en una barra normal (fuera de banda en breakouts). Banda
plana (`upper == lower`, división degenerada) publica explícitamente `None`
esa barra — nunca un valor fabricado, y sin dejar el valor stale de la barra
anterior (`RegistryAdapter` persiste keys entre `.set()` — un `skip` silencioso
dejaría leer el %B de la barra previa).

### Cross flags (`macd_cross_{tf}`, `stoch_cross_{tf}`, `ema_20_50_cross_{tf}`)
Flags numéricos de un bar: `+1.0` = cruce hacia arriba ESTA barra, `-1.0` =
cruce hacia abajo ESTA barra, `0.0` = sin cruce. Un cruce es un flip de
`sign(a - b)` vs el sign de la barra anterior (macd vs macd_signal, stoch_k vs
stoch_d, ema_20 vs ema_50). Publican `None` mientras cualquiera de los dos
inputs no haya convergido (ver "Máscara de convergencia" abajo) — el estado
`prev_sign` se resetea a `None` en ese caso, así el PRIMER bar convergido
nunca fabrica un cruce espurio contra un sign pre-convergencia.

### Máscara de convergencia (ADR-0012)
`initialized ≠ convergido`. Los suavizadores recursivos (EMA/Wilder RMA/MACD)
siembran desde la primera muestra y quedan sesgados-temprano por ~3× su
período — en un cache Cribado construido por chunks (`build_cache_nautilus.py`),
eso es un artefacto de borde de chunk: `initialized == True` pero el valor
está sesgado, y el sesgo difiere por chunk (pseudo-señal no reproducible).

Desde ADR-0012, `_publish()` y `get_indicators()` gatean cada key en
`initialized AND converged` (contador de bars-alimentados ≥ umbral de
convergencia por indicador; ver `_CONVERGE_BARS` en `technical_actor.py`).
Las keys de ventana finita (SMA/WMA/Donchian/Stoch/ROC/BB) convergen exacto
al llenar su ventana — el gate es un no-op vs `initialized`. Los cross flags
heredan la convergencia de SUS DOS inputs (ver arriba).

**Keys enmascaradas (`None`) en un cache Cribado con warmup=60d** (el warmup
default actual — ver `docs/NAUTILUS_BACKTESTER_USAGE.md`):

- `ema_4h_200` (converge a 100d)
- `ema_1D_200` (converge a 600d — inalcanzable en la práctica)
- `ema_1D_50` (converge a 150d)
- `macd_1D`, `macd_signal_1D`, `macd_hist_1D` (convergen a ~78–87d)
- `adx_1D` (converge a ~84d)
- `changepoint_prob_1D`, `changepoint_detected_1D`, `changepoint_run_length_1D` (BOCPD, converge a 250d)

En un **Replay Nautilus fresco** (no-cache) estas mismas keys leen `None`
hasta que la ventana de replay alcance su umbral de convergencia — mismo gate,
mismo código, sin excepción por lane (fidelity: un solo code path). Ver
ADR-0012 (`docs/ADR/ADR-0012-highTF-cache-convergence-mask.md`) para la tabla
completa de umbrales por key/TF y el razonamiento.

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
TechnicalIndicatorsActor (Actor #20 en engine_runner.py)
├── on_start() — subscribe to 5 BarTypes (5m/15m/1h/4h/1D)
├── on_bar(bar)
│   ├── _update_indicators(ind, bar) — feed all 13 Nautilus indicators
│   └── _publish(ind, tf) — write 30 keys to RegistryAdapter
└── expected_keys(tf) — static list for tests/introspection
```

El actor es **bar-only** — no está en `actors_tick`, solo en `actors_with_bar`. No se ejecuta por trade tick, solo por bar close.

---

## Tests

`backend_nautilus/tests/test_technical_indicators.py` — 13 tests:

| Test | Verifica |
|---|---|
| `test_smoke_instantiate` | Actor instancia sin error |
| `test_expected_keys_helper` | `expected_keys()` retorna 30 keys por TF |
| `test_smoke_bar_update_publishes` | Después de 220 barras, las keys aparecen en el registry |
| `test_sanity_rsi_range` | RSI ∈ [0, 100] |
| `test_sanity_bb_order` | BB upper ≥ middle ≥ lower |
| `test_sanity_ema_convergence` | EMA-20 converge a precio flat |
| `test_sanity_atr_positive` | ATR ≥ 0 |
| `test_sanity_stochastics_range` | Stoch K, D ∈ [0, 100] |
| `test_sanity_donchian_order` | Donchian upper ≥ middle ≥ lower |
| `test_sanity_keltner_order` | Keltner upper ≥ middle ≥ lower |
| `test_multiple_tfs_independent` | 5m y 1h se actualizan independientemente |
| `test_no_wallclock_in_on_bar` | Guarda estática: el source del actor no contiene `time.time`/`datetime.now`/`monotonic`/`perf_counter` |
| `test_registry_keys_all_tfs` | Los 5 TFs publican keys después de 30 barras |

Tests numéricos de referencia (Pass A) + hardening (Pass B): WMA linear real
(`test_wma_is_linear_weighted_not_sma`), ATR/RSI Wilder, Keltner-ATR Wilder,
DI% canónico (`test_dmi_is_canonical_di_percent`, `test_dmi_guards_zero_atr`),
determinismo de dos corridas (`test_two_run_determinism`) y observabilidad de
falla/freeze (`test_raising_indicator_surfaces_warning`).

```bash
"C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe" \
    -m pytest backend_nautilus/tests/test_technical_indicators.py -v
```

---

## Archivos

| Archivo | Descripción |
|---|---|
| `backend_nautilus/indicators/technical/__init__.py` | Init del módulo |
| `backend_nautilus/indicators/technical/technical_actor.py` | Actor principal (350 LOC) |
| `backend_nautilus/tests/test_technical_indicators.py` | 13 tests |
| `backend_nautilus/backtest/engine_runner.py` | Wiring del Actor #20 |
| `docs/MODULO_3_3_TECHNICAL_INDICATORS.md` | Este documento |
