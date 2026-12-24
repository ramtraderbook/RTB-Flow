# Backtest Indicator Tiers — qué podés usar HOY sin meter las patas

> **Baseline vigente:** Layering y los seis actores raw-L2 Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement están implementados para fresh Replay Nautilus, SCREENING-only y sin promoción. En paper, `evaluation.mode: interval`/`on_change` admite los doce actores depth detrás de `--allow-screening-depth-live` (libro público único: raw 100 ms y bucketed 1 s con el bucketing del recorder y mark price; sin promoción, sigue SCREENING-only). Testnet/mainnet rechazan los once actores no-Layering con exit 2 antes de red/nodo; el bar_close previo conserva su rechazo. El carril L2 de sensibilidad EXPERIMENTAL no certifica fidelidad book/queue/fill; ésta sigue pendiente. Ver [alcance y límites](NAUTILUS_RAW_DEPTH_REPLAY.md).

Esta guía te dice qué indicadores son backtesteables **ahora mismo** y cuáles necesitan algo previo. La pensaste para evitar el caso "0 trades silenciosos" (estrategia que el backtester aceptaba pero no podía computar sus indicadores).

**Spoiler tranquilizador:** el sistema te protege solo. Si un YAML referencia un indicador no computable, el gate aborta con el ofensor exacto. Si usás el Generator (manual/auto/LLM), el catálogo filtrado ni siquiera te lo ofrece. **No podés operar a ciegas.** Esta guía es para que entiendas *qué* tenés disponible y *por qué*, no para que andes evitando errores a mano.

---

La cobertura LLM lee datos crudos actuales; un cache construido antes de un backfill puede seguir sin esos valores (ver [LLM Generator](LLM_GENERATOR.md)).

## La regla en una línea

> **Mayoría de 3.0 + 3.1 → usable ya en Nautilus. `liq_*` está portado, pero solo produce señales en rangos con forceOrder grabado; sin data publica `None`. `dom_*`, `bid_walls`/`ask_walls`/`nearest_*_wall`/..., `stacking_*`/`sat_on_*` y `exhaustion_*` (3.2 DOM + WALLS + STACKING + EXHAUSTION) → portados con trust tier SCREENING-only, no promoción; `refreshing_*` ahora selecciona un actor raw separado, no el cálculo bucketed. `layering_*` → portado vía el nuevo feed L2 crudo (piloto, SCREENING-only, ver `docs/NAUTILUS_L2_DEPTH_FEED_DESIGN_SPIKE.md`). Cribado no tiene feed depth y rechaza fail-closed cualquier estrategia depth antes de cargar cache: su ejecución requiere fresh Replay Nautilus. Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement/Refreshing → Replay SCREENING con claves explícitas, no live ni promoción. lthttf_* y la validación empírica/live operativa → deuda pendiente.**

---

## Tier 1 — Backtesteable HOY sin acción tuya (~633 indicadores)

Funciona sobre tus aggTrades históricos (2025-01-01 → 2026-04-15, ~470 días). Cero setup.

**Módulo 3.0 General — los 130 indicadores funcionan.**
- VWAP (session, 5m/15m/1h/4h/1D)
- Volume Profile trade-based (vpoc/vah/val 4h/1D/1W + `_position` + `_tap` + `value_area_state_{tf}` — 4h/1D/1W/1M/6M/1Y, categórico `ABOVE_VA`/`BELOW_VA`/`INSIDE_VA`, ausente durante warmup; intrabar por trade, no bar-stable — ver caveat en `manual/INDICATOR_MODULES_3X.md` §2.4). **P1a (2026-07-07):** +4 keys derivadas por TF (`price_vs_vpoc_{tf}_pct`, `price_vs_vah_{tf}_pct`, `hvn_nearest_{tf}`, `lvn_nearest_{tf}` — 6 TFs, `None` en warmup, nunca `0.0`) en ambos motores (`backend/indicators/general/volume_profile.py` y `backend_nautilus/indicators/general/volume_profile.py`). **Post-merge: rebuildear el cache de Cribado** (`build_cache_nautilus.py`) — el `code_hash` drift lo invalida.
- Naked VPOCs (count, nearest_above/below)
- OHLCV
- Volume stats (avg, percentile, zscore, atr, sma_long/short, regime, unusual, increasing)
- Trade activity (count, regime, vol_divergence)
- Price levels (prev_high/low daily/weekly, breakouts)
- OI (tracker + alignment + squeeze)
- Net positions
- bar_stats
- Funding

**Módulo 3.1 OrderFlow — indicadores portados a Nautilus excepto Depth 3.2.**
- Delta (current, cumulative, accum por TF)
- CVD (value, direction, divergence, divergence_strength)
- Imbalance (buy/sell count, percentile, diagonal, dominant, stacked count)
- Absorption (active/cluster boolean gated by percentile-rank of |delta| ≥P75 + symmetric flat-price band; NOT a ratio — see `manual/INDICATOR_MODULES_3X.md` §Absorption)
- Trapped (longs/shorts active)
- Footprint (vpoc/vah/val, profile counts, sub-variantes)
- Sweep detected
- Aggressive burst detected
- Naked VPOC nearest (count, distance, bars)
- OI signals (squeeze, divergence)
- Generator LLM excluye `oi_*` y `liq_*` si falta cualquier día de la ventana o de los 20 días previos de OI / 30 de liquidaciones; una muestra por día no garantiza continuidad ni warmup efectivo (fuentes y límites en [cobertura](LLM_GENERATOR.md#cobertura-de-oi-y-liquidaciones-del-catálogo-llm)).
- Liquidations (`liq_*`) cuando hay forceOrder histórico grabado; sin data publica `None` y no dispara condiciones.
- VPIN (`vpin_*`) desde aggTrades: bucket fijo de 50 BTC, ventana 50 buckets, percentil/gate de toxicidad; durante warmup publica `None`. Catalog-discoverable en `backend/llm/semantic_catalog.yaml` (family `orderflow_event`). Gate de entrada de ejemplo (fail-closed en warmup, cero código nuevo del evaluador) en `backend/signals/strategies/vpin_toxicity_gate_scalp_long.yaml`.
- Flow EMA (`flow_ema_5m`/`_15m`/`_1h`/`_4h`/`_1D`) desde `FlowEmaActor`: EMA de `delta_{tf}` al cierre de barra (seed = primer valor, sin warmup SMA), mismo período por TF que `DELTA_ACCUM_BARS_BY_TF` (5m=96, 15m=64, 1h=24, 4h=42, 1D=30). Sin reset diario — indicador de smoothing/tendencia continuo. Catalog-discoverable en `backend/llm/semantic_catalog.yaml` (family `orderflow_momentum`, mismo family que `delta_{tf}`).
- Trade Velocity (`trade_velocity_rate`, `trade_velocity_z`, `trade_velocity_bucket_count`) desde `TradeVelocityActor`: tasa de trades (trades/segundo) en buckets fijos de 10s sim-time, stream global sin sufijo TF; event-driven por tick, sin dependencia de otros actores. `trade_velocity_rate` publica el bucket con MAYOR actividad (**pico**, no necesariamente el último bucket cerrado del batch); `trade_velocity_z` es el z-score contra baseline rolling de 180 buckets (30min), `None` durante warmup. Catalog-discoverable en `backend/llm/semantic_catalog.yaml` (family `orderflow_event`).
- POI (`poi_*`) desde footprint trade-based: zonas por bin de $10 con volumen dominante > 2× mediana; no usa Depth/DOM. Los 8 escalares por TF (`poi_buy_count`/`poi_sell_count`/`poi_nearest_buy`/`poi_nearest_sell` + los 4 `unfinished_auction_*`) están catalog-discoverable en `backend/llm/semantic_catalog.yaml` (change: indicator-debt). Las LISTAS de zonas (`poi_buy_zones_{tf}`/`poi_sell_zones_{tf}`) NO se bridgean por diseño: su campo `ratio` usa el sentinel `POI_PURE_SIDE_RATIO=999.0` (DISPLAY-ONLY, nunca ordenar/thresholdear).
- Unfinished Auctions (`unfinished_auction_*`) desde footprint trade-based: extremo high/low con volumen agresivo de ambos lados; no es semántica DOM. Catalog-discoverable (change: indicator-debt): `high`/`low` (bool), `high_price`/`low_price` (float, pueden ser `None`).

**Modo a usar:** `precise` o `full` (ambos hacen trade-aware replay). `fast` también sirve pero con menor fidelidad de order flow.

**Warmup:** indicadores como `volume_1D_sma_long`, `*_zscore`, `*_percentile` necesitan ventanas largas para tener sentido (mínimo ~14 días para 1D-based, mejor 30+). En ventanas chicas devuelven `None` durante la fase de calentamiento — el motor lo trata como condición no cumplida, no como error.

---

## Tier 2 — Portado pero depende de data grabada por `LiquidationRecorder` (145 keys)

La familia completa `liq_*` del módulo OrderFlow ya está portado a Nautilus mediante `LiquidationActor`. Binance **no vende** histórico de liquidaciones para BTCUSDT UM — el stream `forceOrder` es solo WebSocket en vivo. Por eso hace falta data grabada a Parquet diario, **igual que el `DepthHFRecorder` hace con depth**. Si el rango no tiene data de liquidaciones, el actor publica `None` para todo `liq_*`; nunca fabrica ceros.

**Familias incluidas (28 familias × 5 TFs + 5 globales = 145 keys):**
- Volúmenes/conteos/USD: `liq_long_volume_*`, `liq_short_volume_*`, `liq_total_volume_*`, `liq_long_count_*`, `liq_short_count_*`, `liq_total_count_*`, `liq_long_value_usd_*`, `liq_short_value_usd_*`, `liq_total_value_usd_*`
- Imbalance/dirección: `liq_imbalance_pct_*`, `liq_dominant_*`, `liq_price_direction_*`
- Estadísticas: `liq_above_avg_*`, `liq_bar_range_pct_*`, `liq_events_per_min_*`, `liq_count_percentile_*`, `liq_value_percentile_*`, `liq_percentile_ready_*`, `liq_window_label_*`
- Señales derivadas: `liq_signal_*`, `liq_severity_*`, `liq_context_*`, `liq_readiness_*`
- Raw (pre-confirmación): `liq_raw_signal_*`, `liq_raw_dominant_*`, `liq_raw_context_*`
- Confianza: `liq_confidence_score_*`
- Cascadas (globales, sin TF): `liq_cascade_active`, `liq_cascade_count`, `liq_cascade_direction`, `liq_cascade_volume`

### Acción para habilitarlos

1. **Reiniciar el backend** (`python scripts/supervisor.py stop` y `start`). El recorder se activa al arrancar y graba en `data/btcusdt/liquidations/YYYY-MM-DD.parquet`.
2. **Dejar correr** — días o semanas según cuánta historia querés. Para que los percentiles/regimes signifiquen algo, mínimo ~30-60 días.
3. **Backtestear sobre rangos donde haya data grabada.** Si pedís un rango sin data, Nautilus publica `None` para `liq_*` y las condiciones quedan no cumplidas; no se fabrican señales.

> **Nota post-`liq-backtest-seeding` — rebuild del cache Cribado:** el feed forceOrder ahora está wired (cursor sim-time as-of, `LiquidationActor._drain_up_to()`). Cualquier cache de Cribado (`build_cache_nautilus.py`) construido ANTES de este cambio quedó con `liq_*` siempre `None` — el `code_hash` del cache detecta el drift y se invalida automáticamente (`cache.py:272`), forzando un rebuild antes de confiar en señales `liq_*` desde cache. El `actor_plan_hash` NO cambia — `LiquidationActor` ya estaba en `FULL_ACTOR_ORDER`, no es un actor nuevo.

> **Nota post-`net-positions-backtest-feed` — rebuild del cache Cribado:** el feed topLongShortPositionRatio ahora está wired (mismo patrón: cursor sim-time as-of, `NetPositionsActor._drain_up_to()`). Cualquier cache de Cribado construido ANTES de este cambio quedó con `net_*` siempre `None` — el `code_hash` del cache detecta el drift (el actor pasó a leer parquet + drenar por cursor) y se invalida automáticamente, forzando un rebuild antes de confiar en señales `net_*` desde cache. El `actor_plan_hash` NO cambia — `NetPositionsActor` ya estaba en `FULL_ACTOR_ORDER`, no es un actor nuevo. **Retención del endpoint:** `/futures/data/topLongShortPositionRatio` tiene la misma ventana de ~30 días de Binance que `openInterestHist` — historial más viejo es irrecuperable (mismo caveat que el OI histórico, ver `CLAUDE.md` sección "Estado del Proyecto"). Backtests fuera de esa ventana reciente publican `net_*` en `None`, no fabrican datos.

### Importante — semántica antes de usar

Estos no son indicadores "simples" (como VWAP). Son **señales derivadas**: percentiles, regimes, dominancias, scores. Tres consecuencias prácticas:

- **Necesitan masa de datos** para que el percentil signifique algo. Con 3 días de liquidaciones grabadas, `liq_value_percentile` es ruido. Con 60 días, empieza a ser señal.
- **Necesitás entender la semántica.** Antes de usar `liq_cascade_active = True` en un YAML, leé en [`manual/INDICATOR_MODULES_3X.md`](../manual/INDICATOR_MODULES_3X.md) qué define una cascada (ventana, umbral, etc.). Sino estás operando una caja negra.
- **Empezá por Tier 1.** No saltes a Tier 2 hasta que tengas un baseline funcional. Primero encontrá edge con los ~633 indicadores ya disponibles; agregá `liq_*` como capa cuando una estrategia concreta lo pida.

---

## Módulo 3.3 Technical (`atr_*`, `rsi_*`, `ema_*`, ...) — Nautilus, Tier 1

Indicadores técnicos built-in de NautilusTrader (`TechnicalIndicatorsActor`,
`backend_nautilus/indicators/technical/`). **Net-new en Nautilus, sin counterpart
legacy** → la parity cross-engine es N/A. Se computan sobre bar closes de los 5 TFs
(solo aggTrades/bars; **cero setup**, Tier 1). Publican 30 keys × 5 TFs = 150 registry
entries (incluye `adx_{tf}`, `macd_signal_{tf}`, `macd_hist_{tf}` — ver Módulo 3.3.1
más abajo). Advertidos en `backend/llm/semantic_catalog.yaml` bajo la sección top-level
`technical:` con familias **type-specific** `technical_momentum` / `technical_volatility`
/ `technical_trend` (NO la family orderflow `market_structure`), **excepto la única
key que nunca inicializa en ventanas realistas** (`ema_1D_200`, ver más abajo), que
está OMITIDA del catálogo → 149 keys advertidas de las 150.

**Familias (reemplazar `{tf}` con 5m/15m/1h/4h/1D):**

| Familia | Keys | Notas de convención |
|---|---|---|
| ATR | `atr_{tf}` | **Wilder RMA** (clásico/TradingView), no SMA-of-TR |
| Bollinger | `bb_{tf}_upper/middle/lower/width` | media = SMA(20) del precio típico (H+L+C)/3, std poblacional; `width=(u-l)/m` |
| Donchian | `donchian_{tf}_upper/middle/lower` | canal 20 barras |
| Keltner | `keltner_{tf}_upper/middle/lower` | media = EMA(20); ATR interno **Wilder** |
| RSI | `rsi_{tf}` | **Wilder**, escalado a [0,100] (= RSI clásico/TradingView) |
| Stochastics | `stoch_{tf}_k/_d` | [0,100] |
| ROC | `roc_{tf}` | FRACCIÓN (0.002 = +0.2%), no porcentaje |
| MACD | `macd_{tf}`, `macd_signal_{tf}`, `macd_hist_{tf}` | línea (EMA12−EMA26) + señal (EMA9 de la línea) + histograma (`macd − signal`). Señal/hist se publican al inicializar la EMA9 |
| EMA/SMA/WMA | `ema_{tf}_20/50/200`, `sma_{tf}_50`, `wma_{tf}_20` | `wma` es WMA lineal real (pesos 1..20), NO una SMA |
| DMI / ADX | `dmi_plus_{tf}`, `dmi_minus_{tf}`, `adx_{tf}` | **DI% canónico [0,100]** = `100·Wilder(±DM)/ATR_wilder`, NO ±DM crudo. `adx_{tf}` = Wilder ADX(14) hand-rolled (`_WilderAdx`, NautilusTrader no trae ADX), fuerza de tendencia [0,100] direction-agnostic |

**Convención Wilder (importante):** ATR, RSI, el ATR interno de Keltner y el
suavizado del DMI usan `ma_type=WILDER` → coinciden con TradingView. Si calibrás
umbrales contra TradingView, usá estos valores tal cual.

**Realidad de warmup — NO es "14 días alcanza para todo".** El warmup depende de
TF × período: `días ≈ período_barras × duración_TF`. Las MAs de período largo en
TFs altos **no se inicializan** en una ventana de 1–3 meses y publican `None` ahí:

| Key | Barras | Días-equivalente | Disposición |
|---|---|---|---|
| `ema_1D_200` | 200 | ~200 días → **nunca en ventana realista** | OMITIDA del catálogo |
| `ema_4h_200` | 200 | ~33 días | ADVERTIDA con caveat de warmup largo |
| `sma_1D_50` / `ema_1D_50` | 50 | ~50 días | ADVERTIDA con caveat de warmup largo |

Solo `ema_1D_200` está **OMITIDA del catálogo semántico** (no la ofrece el LLM
Generator; una condición manual que la use no valida) — advertir una key
permanentemente muerta como usable sería deshonesto. `ema_4h_200`, `sma_1D_50` y
`ema_1D_50` **SÍ** convergen en ventanas de 2–6 meses de Replay Nautilus (el repo
tiene ~516 días contiguos), así que están advertidas con un caveat explícito de
warmup largo (≥~33/50 días de ventana). El resto (5m/15m/1h + los períodos cortos)
es Tier-1 usable sin caveat.

**`initialized` ≠ convergido.** EMA/Wilder/MACD siembran desde el PRIMER valor →
los primeros ~3–5× período valores publicados como válidos están sesgados-temprano.
Descartá ese buffer de convergencia al inicio de la ventana (tratalo como warmup,
no como señal). Detalle completo en [`docs/MODULO_3_3_TECHNICAL_INDICATORS.md`](MODULO_3_3_TECHNICAL_INDICATORS.md).

**Trust tier:** los indicadores 3.3 son fidelity-clean (bar-close only, sim-time
de `bar.ts_event`, deterministas) — no tienen el gate SCREENING-only de 3.2. Usables
en Cribado y, sujeto a warmup honesto, en el ladder normal de promoción.

**Máscara de convergencia (ADR-0012) — keys que quedan en `None` con el warmup
default actual (60 días, ver `docs/NAUTILUS_BACKTESTER_USAGE.md`).** `initialized`
NO es lo mismo que "convergido" (ver arriba): en un cache Cribado construido por
chunks, un indicador `initialized == True` pero cold-start-biased es un artefacto
de borde de chunk no reproducible. Desde ADR-0012 el gate de publicación es
`initialized AND converged` (mismo código en cache, Replay Nautilus fresco y live —
un solo code path, sin excepción por lane). Con warmup=60d, estas keys quedan
SIEMPRE en `None` en el cache (necesitan 78–600 días para converger, fuera de
alcance):

- `ema_4h_200` (converge a 100d)
- `ema_1D_200` (converge a 600d)
- `ema_1D_50` (converge a 150d)
- `macd_1D`, `macd_signal_1D`, `macd_hist_1D` (convergen a ~78–87d)
- `adx_1D` (converge a ~84d)
- `changepoint_prob_1D`, `changepoint_detected_1D`, `changepoint_run_length_1D` (BOCPD, converge a 250d)

En un Replay Nautilus fresco de ventana larga (varios meses+) estas mismas keys SÍ
pueden converger si la ventana supera su umbral — el gate es el mismo, solo cambia
cuántos bars ya se alimentaron. Tabla completa de umbrales por key/TF en
[`docs/ADR/ADR-0012-highTF-cache-convergence-mask.md`](ADR/ADR-0012-highTF-cache-convergence-mask.md).

---

## Módulo 3.2 Depth — matriz de estado (de un vistazo)

> **Antes de escribir un YAML de depth, mirá esto.** Es la fuente única de qué indicadores del Módulo 3.2 podés usar HOY vs cuáles todavía no. Detalle por detector en las secciones de abajo. Estado espejado en Engram (`project/module-3.2-depth-nautilus-status`).

| Detector | Estado | ¿Usable en YAML hoy? | Qué lo define |
|----------|--------|----------------------|---------------|
| **DOM** (`dom_*`) | ✅ **LISTO** (screening) | Sí — 8 keys reales + 3 en `None` (best_bid/spread/spread_ticks) | Portado; data bucketeada $100 |
| **WALLS** (`bid_walls`/`ask_walls`/`nearest_*_wall`/`*_wall_*`) | ✅ **LISTO** (screening) | Sí — 13 keys, granularidad bucket-floor | Portado; z-MAD adaptativo |
| **STACKING** (`stacking_*`/`sat_on_*`) | ✅ **LISTO** (screening) | Sí — 11 propias; refreshing selecciona ahora su actor raw separado | Portado; ventana 5min sim-time |
| **EXHAUSTION** (`exhaustion_*`) | ✅ **LISTO** (screening) | Sí — 7 keys, todas reales | Portado; umbral legacy `mean*0.2` verbatim (scale-invariant, bucket-safe) |
| **LAYERING** (`layering_*`) | ✅ **LISTO** (screening) | Sí — 11 keys reales | Portado (`LayeringActor`, piloto del nuevo feed L2 crudo `RawL2Snapshot`, NO bucketed); solo backtesteable en ventanas con L2 grabado (recorder arrancó 2026-07-09) — ver `docs/NAUTILUS_L2_DEPTH_FEED_DESIGN_SPIKE.md` |
| **PULLING** | ✅ **REGISTRADO** (partial/SCREENING) | 9 claves explícitas, sólo fresh Replay | Raw L2 + trades; atribución de ejecuciones, no buckets; sin promoción ni live |
| **SPOOFING** | ✅ **REGISTRADO** (partial/SCREENING) | 8 claves explícitas, sólo fresh Replay | Retiro inferido >80%, excluye ejecución acumulada; no prueba intención/manipulación |
| **FLIPPING** | ✅ **REGISTRADO** (partial/SCREENING) | 7 claves explícitas, sólo fresh Replay | Paredes por precio exacto; asociación no identifica participantes |
| **LTHT/STHT/channeling** | ✅ **REGISTRADO** (partial/SCREENING) | 12 claves explícitas, sólo fresh Replay | Edad observada de paredes exactas; `lthttf_*` NO es un alias |
| `lthttf_*`, heatmap-a-precio | ⏳ **PENDIENTE** | **NO** — no publican esos indicadores en Nautilus | Feed raw L2 disponible; falta implementación propia, no asumir soporte por prefijo |
| **Absorción pasiva** | ✅ **REGISTRADA** (partial/SCREENING) | 5 claves explícitas, sólo fresh Replay | Raw L2 + trades por precio exacto/lado (diferencia aprobada frente a Legacy); SAT no cambia. Volumen por actualización calificante, expiración por inactividad; ver [límites](NAUTILUS_RAW_PASSIVE_ABSORPTION.md) |
| **`pay_movement`** | ✅ **REGISTRADO** (partial/SCREENING) | 7 claves explícitas, sólo fresh Replay | Pull+stack del mismo lado en ≤200 ms, $10–$200, ≥1 BTC y tolerancia ≤30%; no identidad de participantes ni prueba de manipulación. Ver [contrato](NAUTILUS_RAW_PAY_MOVEMENT.md) |
| `queue-position` | 🔴 **IMPOSIBLE** | No, y no lo será | Binance no expone order IDs (stream público). Solo un modelo FIFO probabilístico (otro proyecto) |
| `ob_depth`, `wall_persistence`, `passive_level_tracker` | ⚪ **SOLO-VIVO** | No en backtest | Dependen de REST polling / SQLite 14 días — **sin fuente para backtest**. **NO** los desbloquea el recorder L2; necesitan su propio upgrade de captura |

**Regla de oro:** los doce actores depth (4 bucketed + Layering/Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement/Refreshing) requieren fresh Replay Nautilus para validación y son SCREENING-only/non-promotables. Cribado los rechaza antes de leer cache. Las familias de la tabla NO habilitan claves arbitrarias o sufijos: sólo las claves publicadas de cada actor. En paper, una estrategia `interval`/`on_change` puede usar los doce con `--allow-screening-depth-live` sobre el libro público del feed (raw 100 ms, bucketed 1 s con bucketing del recorder); testnet/mainnet rechazan los once no-Layering y nada de esto concede promoción.

**Trust tier — TODO 3.2 es SCREENING-only.** No es un modo de ejecución. Fresh Replay y el carril P1.3 de sensibilidad ya existente **NO** conceden promoción a VALIDATED/paper/testnet/real. Calibración de fills y evidencia empírica son pendientes independientes; el override de Layering tampoco promueve. Ver `docs/NAUTILUS_STATUS.md` §4.2.

---

## Módulo 3.2 DOM (`dom_*`) — Nautilus, SCREENING-only

**Fuente de datos: DOM agregado bucketed en $100, no L2 crudo.** `data/btcusdt/depth_snapshots/*.parquet` es grabado por `backend/recorder/depth_hf_recorder.py` desde `DOMProcessor` (`backend/indicators/depth/dom.py`, `GROUP_SIZE=100`) — verificado empíricamente contra el parquet real: los precios grabados son múltiplos exactos de $100 con gaps (`70200, 70100, 70000, ...`), y es común que `bid_price_0 == ask_price_0` (ambos lados comparten el bucket del mid). Cada "nivel" grabado es un bucket de $100, **no** un rung crudo del order book (finding Engram #2300). El actor Nautilus (`DepthSnapshotActor`, `backend_nautilus/indicators/depth/depth_actor.py`) consume `BucketedDepthSnapshot` — un tipo de dato Nautilus propio (`@customdataclass`) — y NO usa `OrderBookDepth10` nativo (que asumiría rungs crudos con spread real de top-of-book, dato que esta fuente no tiene).

**8 keys recuperables (valores reales) + 3 keys `None` (no recuperables desde buckets):**

| Key | Backtest (bucketed) | Live (WS raw book) |
|---|---|---|
| `dom_levels` | ✅ agregado real por bucket $100 | ✅ real |
| `dom_bid_total` | ✅ real | ✅ real |
| `dom_ask_total` | ✅ real | ✅ real |
| `dom_ratio` | ✅ real | ✅ real |
| `dom_imbalance_pct` | ✅ real | ✅ real |
| `dom_pressure` | ✅ real | ✅ real |
| `dom_mid_price` | ✅ real (viene de `mark_price` grabado, NO del piso de bucket colapsado) | ✅ real |
| `dom_best_ask` | ⚠️ bucket-granular — el `price` es el piso del bucket ask más cercano al mid (NO un best-ask crudo); la `qty` sí es un agregado real de ese bucket | ✅ real (rung crudo) |
| `dom_best_bid` | ❌ `None` — necesita best-bid crudo, no grabado en buckets | ✅ real |
| `dom_spread` | ❌ `None` — necesita spread crudo top-of-book, no grabado | ✅ real |
| `dom_spread_ticks` | ❌ `None` — idem `dom_spread` | ✅ real |

Los 3 keys no recuperables **nunca** se fabrican con un valor fantasma (piso de bucket, cero, etc.) — resuelven a `None` en el registry (una estrategia YAML que los referencia queda con esa condición no cumplida, no con un valor inventado), y el actor emite un warning de cobertura **una sola vez** por corrida: `depth(backtest): dom_best_bid/dom_spread/dom_spread_ticks unavailable from bucketed source -> None (raw L2 not recorded)`.

**Trust tier: SCREENING-only.** `dom_*` requiere fresh Replay Nautilus: Cribado falla cerrado antes de cargar cache porque no tiene feed depth. Ni ese Replay ni el carril L2 EXPERIMENTAL conceden promoción a VALIDATED/paper/testnet/real; la calibración y evidencia empírica siguen pendientes.

**Componentes excluidos de este slice (deuda técnica, live-only):**

| Componente | Depende de | Fallback en backtest |
|---|---|---|
| `ob_depth` (OB Depth REST 5%/10%) | Polling REST 30s en vivo, sin histórico grabado | `None` + warning de cobertura, una sola vez |
| `wall_persistence` / `passive_level_tracker` | Historial 14 días en SQLite (solo live) | `None` + warning de cobertura, una sola vez |

Ambos siguen el mismo contrato: nunca un stub silencioso ni un valor derivado del piso de bucket — `None` explícito + warning visible, el mismo patrón que el under-seeding de OI histórico (ver `manual/INDICATOR_MODULES_3X.md`).

**Baseline histórico de este slice bucketed:** en ese momento se listaban spoofing, layering, flipping, LTHT/absorción pasiva, queue-position y price-heatmap como detectores sub-bucket pendientes. Desde entonces Layering/Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement se portaron sobre raw L2, no sobre buckets. La deuda restante y las limitaciones de promoción se describen en la matriz actual.

---

## Módulo 3.2 WALLS (`bid_walls`/`ask_walls`/`nearest_*_wall`/...) — Nautilus, SCREENING-only

**13 keys, TODAS recuperables** desde `BucketedDepthSnapshot` (mismo actor planner slice que DOM, `WallActor` en `backend_nautilus/indicators/depth/wall_actor.py`): `bid_walls`, `ask_walls`, `bid_wall_count`, `ask_wall_count`, `bid_wall_near_price`, `ask_wall_near_price`, `nearest_bid_wall`, `nearest_ask_wall`, `wall_dominant`, `thick_wall_bid`, `thick_wall_ask`, `wall_total_bid_qty`, `wall_total_ask_qty`.

**Granularidad bucket-floor, no precio exacto.** Cada wall vive a un precio que es el PISO de un bucket $100 (`_bucket(price)`), no un precio crudo del book — misma asimetría real-qty/bucket-floor-price que `dom_best_ask` en el DOM slice. Si más adelante se graba L2 crudo, walls exactos por precio son la mejora futura natural.

**Threshold DIFERENTE al legacy `WallDetector`.** El legacy usa constantes estáticas (`WALL_THRESHOLD_ABS=5.0 BTC`, `avg + 2σ`) tuneadas sobre la población de precios crudos. `WallActor` usa un umbral z-score-MAD adaptativo (`sigma_eq = max(1.4826×MAD, 0.01)`, wall si `z >= Z_WALL=2.0`, thick wall si 3+ buckets consecutivos con `z >= Z_THICK=1.5`), calcado del modelo vivo de `PassiveLevelTracker` — estadísticamente más sólido sobre sumas por bucket. Por diseño, esto significa que la parity contra legacy es un chequeo suelto (mismo orden de magnitud), **no** igualdad exacta — ver `backend_nautilus/tests/test_walls_parity.py`.

**Trust tier: SCREENING-only** — mismo régimen que `dom_*`: requiere fresh Replay Nautilus (Cribado falla cerrado sin feed depth). Ni Replay ni el carril P1.3 EXPERIMENTAL conceden promoción; la fidelidad calibrada y evidencia empírica siguen pendientes.

---

## Módulo 3.2 STACKING (`stacking_*`/`sat_on_*`/`refreshing_*`) — Nautilus, SCREENING-only

**11 keys propias + fallback de 3 keys `None` cuando no hay RefreshingActor** desde `BucketedDepthSnapshot` (mismo actor planner slice que DOM/WALLS, `StackingActor` en `backend_nautilus/indicators/depth/stacking_actor.py`, con el cálculo de deltas delegado a `BucketDeltaTracker` en `backend_nautilus/indicators/depth/bucket_delta_tracker.py`):

| Key | Backtest (bucketed) | Live (WS raw book + trades) |
|---|---|---|
| `stacking_bid_volume_5m` | ✅ real | ✅ real |
| `stacking_ask_volume_5m` | ✅ real | ✅ real |
| `stacking_bid_count_5m` | ✅ real | ✅ real |
| `stacking_ask_count_5m` | ✅ real | ✅ real |
| `stacking_dominant` | ✅ real | ✅ real |
| `stacking_significant_last` | ✅ real | ✅ real |
| `stacking_near_price` | ✅ real (viene de `mark_price` grabado) | ✅ real |
| `stacking_zones` | ✅ real | ✅ real |
| `stacking_direction_signal` | ✅ real | ✅ real |
| `sat_on_bid` | ✅ real | ✅ real |
| `sat_on_offer` | ✅ real | ✅ real |
| `refreshing_levels` | ❌ `None` — necesita correlación EXECUTION/REMOVED_LEVEL contra el stream de trades, sin suscripción a trades en este actor | ✅ real |
| `refreshing_active` | ❌ `None` — idem `refreshing_levels` | ✅ real |
| `refreshing_side` | ❌ `None` — idem `refreshing_levels` | ✅ real |

La tabla describe el actor bucketed; la columna live es **Legacy**, no una certificación del carril Nautilus. StackingActor conserva el fallback `None`/warning por defecto. El builder lo suprime únicamente cuando selecciona RefreshingActor, único escritor raw de esas tres claves: `levels`, `active`, y `BID`/`ASK` o `None` si hay ambos lados. Ver [contrato estricto y observación privada](NAUTILUS_REFRESHING_INTEGRATION.md).

Un bucket de $100 sigue sin resolver ejecución/reposición por precio exacto: no se le agrega una correlación inventada. El núcleo raw usa trades y L2 exacto, con tests nativos y del adaptador de observación; eso no prueba adquisición/paridad real ni habilita trading. Legacy ya usa tiempo de eventos, pero sigue etiquetando bid: no es el oráculo simétrico. [ADR-0011](ADR/ADR-0011-refreshing-keys-none.md) conserva el contexto histórico y una actualización actual.

**Granularidad bucket-floor, no precio exacto** — misma asimetría que WALLS/DOM. **Threshold DIFERENTE al legacy `StackingDetector`**: `StackingActor` deriva significancia con el mismo umbral z-score-MAD adaptativo que WALLS (`z >= Z_SIG=2.0` sobre la población de deltas positivos del snapshot actual, con piso absoluto `SIG_FLOOR_BTC=0.5` cuando la población no alcanza `MIN_POPULATION`), en vez de las constantes estáticas del legacy (`STACKING_SIGNIFICANT_BTC=0.5` fijo). Por diseño, la parity contra legacy es un chequeo suelto (mismo orden de magnitud sobre las keys derivadas de deltas), **no** igualdad exacta — ver `backend_nautilus/tests/test_stacking_parity.py`.

**Desviación SCREENING aceptada (ADR-0006):** el throttle de 0.5s de `WallActor.on_data()`/`StackingActor.on_data()` corta ANTES de tocar el tracker, así que `BucketDeltaTracker.update()` nunca ve los snapshots saltados → la resolución de delta en Cribado es más gruesa que la del detector legacy en vivo por-tick. Tradeoff deliberado de nivel SCREENING, no un gap silencioso. Rationale completo en [`ADR/ADR-0006-throttle-skips-tracker.md`](ADR/ADR-0006-throttle-skips-tracker.md).

**Trust tier: SCREENING-only** — mismo régimen que `dom_*`/WALLS: requiere fresh Replay Nautilus (Cribado falla cerrado sin feed depth). Ni Replay ni el carril P1.3 EXPERIMENTAL conceden promoción; la fidelidad calibrada y evidencia empírica siguen pendientes.

**Nuance pre-primer-mark-tick:** durante la ventana antes del primer tick de mark price, `mark_price<=0` hace que `sat_on_bid`/`sat_on_offer`/`stacking_near_price` lean como `False` (no `None`) — mismo comportamiento sin-data que `ExhaustionActor` (ver abajo), no un bug.

---

## Módulo 3.2 EXHAUSTION (`exhaustion_*`) — Nautilus, SCREENING-only

**7 keys, TODAS recuperables** desde `BucketedDepthSnapshot` (mismo actor planner slice que DOM/WALLS/STACKING, `ExhaustionActor` en `backend_nautilus/indicators/depth/exhaustion_actor.py`): `exhaustion_above`, `exhaustion_below`, `exhaustion_above_zones`, `exhaustion_below_zones`, `exhaustion_nearest_above`, `exhaustion_nearest_below`, `exhaustion_signal`.

**Umbral IGUAL al legacy `ExhaustionDetector`, verbatim.** A diferencia de WALLS/STACKING (que migraron a z-score-MAD adaptativo), `ExhaustionActor` mantiene el umbral estático legacy `mean(qtys) * EXHAUSTION_RATIO` (`EXHAUSTION_RATIO=0.2`, `CONSECUTIVE_LEVELS=3`) sin cambios — es escala-invariante (la media de la población escala con el tamaño del bucket), así que funciona sobre datos bucketed en $100 sin re-tuneo. Por eso la parity contra legacy es **igualdad exacta**, no un chequeo suelto — ver `backend_nautilus/tests/test_exhaustion_parity.py`.

**STATELESS entre snapshots** — a diferencia de `WallActor`/`StackingActor` (que mantienen dicts de estado para `first_seen`/`last_seen`/age), `ExhaustionActor` no guarda estado: cada publicación es una función pura del snapshot actual, igual que el detector legacy.

**Gap honesto de mid-price (C5, no cubierto por la parity test exacta).** `ExhaustionActor` y `DepthSnapshotActor` (`dom_mid_price`) usan `data.mark_price` grabado como el mid contra el cual miden distancia/zonas. Legacy en cambio deriva su `mid_price` del BOOK CRUDO: `DOMProcessor.update()` (`backend/indicators/depth/dom.py`) calcula `mid_price = (best_bid + best_ask) / 2` a partir de los best-bid/best-ask reales, y ESE `mid_price` (no `mark_price`) es el que `module.py` pasa a `ExhaustionDetector.update(bids, asks, mid_price)`. Son dos precios distintos en la realidad (mark price vs mid del book), y pueden divergir en momentos de volatilidad/funding. `test_exhaustion_parity.py` **no detecta esta divergencia** porque alimenta a `ExhaustionDetector` (Legacy) con `snapshot.mark_price` directamente (`legacy.update(bids, asks, snapshot.mark_price)`) en vez de con el `mid_price` que Legacy calcularía en producción desde su propio book — la "igualdad exacta" de esa parity test es real PERO solo prueba que ambos lados calculan igual sobre el MISMO input mid, no que ese input coincide con el comportamiento real de Legacy en vivo. Gap de nivel SCREENING, documentado — no bloquea Cribado, pero no asumir que `exhaustion_*`/`dom_mid_price` en backtest reproducen el mid exacto que vería Legacy en live.

**Granularidad bucket-floor, no precio exacto** — misma asimetría que WALLS/DOM/STACKING (las zonas de agotamiento arrancan/terminan en el piso de un bucket $100, no en un precio crudo del book).

**Trust tier: SCREENING-only** — mismo régimen que `dom_*`/WALLS/STACKING: requiere fresh Replay Nautilus (Cribado falla cerrado sin feed depth). Ni Replay ni el carril P1.3 EXPERIMENTAL conceden promoción; la fidelidad calibrada y evidencia empírica siguen pendientes.

---

## Módulo 3.2 LAYERING (`layering_*`) — Nautilus, SCREENING-only (piloto feed L2 crudo)

**11 keys, TODAS recuperables**, pero desde una fuente DISTINTA a DOM/WALLS/STACKING/EXHAUSTION: `LayeringActor` (`backend_nautilus/indicators/depth/layering_actor.py`) consume el nuevo data-type **`RawL2Snapshot`** (`backend_nautilus/data/depth_data.py`) — el book por-precio reconstruido, no el `BucketedDepthSnapshot` bucketed en $100. Es el detector piloto (Paso 1/§8 de `docs/NAUTILUS_L2_DEPTH_FEED_DESIGN_SPIKE.md`) que valida end-to-end el feed L2 crudo → actor → registry, elegido por ser el más limpio del inventario pendiente (sin dependencia de `_classify`, sin walls, pura forma del book).

**Fuente de datos: `DepthL2Reconstructor` sobre los Parquet diff+checkpoint del `DepthL2RawRecorder`**, con un loader chunked por-día (backtest) y una reconstrucción incremental en vivo desde `@depth@100ms` (live). El L2 crudo solo se graba hacia adelante desde 2026-07-09 — el histórico Ene-Jun **no tiene L2** (irrecuperable, Binance no sirve diffs L2 históricos), así que `layering_*` solo es backtesteable sobre ventanas con L2 grabado.

**Re-autorado sobre sim-time, simétrico bid/ask.** El `time.time()` legacy (`layering.py:41`) está exterminado — el único timestamp es `data.ts_event` del snapshot. Un snapshot con `gap=True`/`no_data=True` nunca computa static layering (degrada a book vacío), sin excepción por lado.

**Trust tier: SCREENING-only** — mismo régimen que DOM/WALLS/STACKING/EXHAUSTION: requiere fresh Replay Nautilus (Cribado falla cerrado sin feed depth). Ni Replay ni el carril P1.3 EXPERIMENTAL conceden promoción; la fidelidad calibrada y evidencia empírica siguen pendientes.

**Nuevos actores exactos:** Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement ya están registrados para Replay SCREENING; [claves, entradas y evidencia](NAUTILUS_RAW_DEPTH_REPLAY.md). La prueba usa callbacks nativos sintéticos, no ejecuta `YAMLSignalStrategy` ni valida PnL/paridad empírica live. Refreshing tiene su [actor raw y API de observación](NAUTILUS_REFRESHING_INTEGRATION.md). **Deuda remanente:** lthttf_* y validación/integración live operativa. El §8 del design spike es la secuencia histórica, no el estado actual.

---

## Módulo 3.1 Changepoint / BOCPD (`changepoint_*`) — Nautilus, SCREENING-only

**15 keys, standalone, independientes de Módulo 3.2 Depth.** `ChangepointActor`
(`backend_nautilus/indicators/orderflow/changepoint_actor.py`) implementa Bayesian
Online Changepoint Detection (Adams & MacKay 2007) sobre `delta_{tf}` (el delta de
barra cerrada que ya publica `DeltaActor`), por timeframe: `changepoint_prob_{tf}`,
`changepoint_detected_{tf}`, `changepoint_run_length_{tf}` para `5m`/`15m`/`1h`/`4h`/`1D`.

**Zero acoplamiento a `MarketModeClassifier`** (`backend_nautilus/signals/market_mode.py`)
— es un segundo horizonte adaptativo de ruptura de régimen de order-flow, complementario
al clasificador macro 4h, no un reemplazo ni un input suyo.

**Nota de fidelidad matemática:** `changepoint_prob_{tf}` es `P(r_t <= k | x_1:t)` con
`k = CHANGEPOINT_SHORT_RUN_WINDOW` (default `3`) — masa posterior sobre run-lengths
CORTOS, no `P(r_t=0)` puntual. Con hazard constante (`CHANGEPOINT_HAZARD_RATE = 1/250`
default), `P(r_t=0)` sola converge algebraicamente al valor exacto del hazard rate en
cada barra (identidad conocida de la recursión BOCPD con hazard constante) — por eso
NO se publica ese valor puntual. Sumar la ventana de run-lengths cortos sí es
data-driven: baja (cerca de `CHANGEPOINT_HAZARD_RATE`) durante calma sostenida, sube
marcadamente hacia `1.0` en las barras siguientes a una ruptura dura, cruzando
`CHANGEPOINT_DETECT_THRESHOLD=0.5` para disparar `changepoint_detected_{tf}`. El
colapso del **MAP run-length** (`changepoint_run_length_{tf}` cae hacia 0 tras una
ruptura dura) sigue siendo la señal corroborante.

**Trust tier: SCREENING-only** — usable en Cribado (filtrar candidatos, "¿genera
señales?"); **NUNCA** rankear ni promover estrategias por el PnL/WR del Cribado que
las referencia.

**Nota sobre el cache de Cribado (chunked warmup):** `changepoint_*` depende de la
ventana de arranque del actor — el posterior BOCPD tiene memoria larga. En el build
chunked del cache de Cribado (14 días de warmup por chunk), cada chunk reinicia el
posterior en frío, por lo que `changepoint_1D` queda bajo-calentado cerca de los
límites de chunk, y el mismo día puede dar valores distintos frente a un Replay
Nautilus fresco sobre una ventana diferente. Tolerable bajo el régimen
SCREENING-only (son señales, no PnL) — relevante solo cuando se rebuildea el cache
de Cribado.

**Warmup fail-closed (Round-2 Judgment-Day fix):** antes de `CHANGEPOINT_WARMUP_BARS`
(default `20`) observaciones por timeframe, `changepoint_prob_{tf}` y
`changepoint_detected_{tf}` se publican como `None` — NO `0.0`/`False`. `TriggerEvaluator`
trata cualquier valor `None` del registry como "condición NO cumplida" para cualquier
operador (`<`, `>`, `==`, ...), así que una condición de régimen calmo tipo
`changepoint_prob_5m < 0.3` nunca se cumple vacuamente durante el warmup de cada TF.
`changepoint_run_length_{tf}` sigue siendo un conteo real de barras desde el arranque
(no `None`) — no es una probabilidad/veredicto, así que no hay riesgo fail-open ahí.

---

## Aceptado por Cribado pero no validable en Replay (gap conocido del planner)

Algunas keys del catálogo las publica su actor y las aceptan el validador de YAML y el Cribado, pero el planner del Replay (`_actors_for_ref` en `backend_nautilus/backtest/actor_planner.py`) no las enruta a ningún actor. Los casos de `value_area_state` descritos abajo son históricos: su ruta ya fue corregida. El Replay corre igual y la estrategia opera con ellas, pero el run termina `EXPERIMENTAL` (`indicator_coverage.unsupported_indicators`) y **no se puede aprobar ni promover**.

Caso medido (2026-11-16): `value_area_state_1D` generó 46 operaciones en un Replay de 14 días y el run quedó `EXPERIMENTAL`. Familias del catálogo entonces sin ruta en el planner, entre otras: `value_area_state_{tf}`, `price_vs_vpoc_{tf}_pct`, `price_vs_vah_{tf}_pct`, `hvn_nearest_{tf}`, `lvn_nearest_{tf}`, `price_prev_high_*`/`price_prev_low_*`, `price_position_*_pct`, `vwap_1m`/`vwap_6m`/`vwap_1y` y derivadas, `ob_depth_*`, `whale_*_{tf}`. Un sondeo del catálogo contra el planner marcó 127 de 1486 keys; es aproximado porque asumió `module: general` para todas.

- **Aviso temprano:** `GET /api/generator/strategies/{id}/replay-approval-preflight` responde `ready: false`, `reason: "replay_cannot_validate"` y la lista, así que "Validar con Replay completo" se niega antes de gastar horas. Usa el mismo planner que el CLI del Replay.
- **Corrección parcial:** `value_area_state_{tf}` para 4h, 1D, 1W, 1M, 6M y 1Y ya se enruta a `VolumeProfileActor` (commit `11d3ef73`). Las demás familias listadas no tienen una ruta equivalente en el planner y requieren verificar el plan antes de Replay; `actor_planner.py` pertenece a la superficie hasheada y editarlo requiere autorización del owner.
- **Segundo caso medido (2026-11-29):** dos estrategias de investigación con `value_area_state_4h` pasaron el Cribado de actividad, pero su plan nativo quedó `WARNING` (3/4 refs mapeadas). El primer Replay fresco corrió completo y terminó `EXPERIMENTAL`; no sirve para aprobar ni para rechazar económicamente. Antes de lanzar Replays de investigación hay que exigir `plan_for_strategies(...).is_promotable` (100% mapeado) sobre el YAML exacto.
- **Decisión del owner (2026-11-29):** se difirió el arreglo para agruparlo con un cambio que invalidara el `code_hash`; la ruta de `value_area_state` se corrigió después. El cache reconstruido #325 es `c8a6bfa8ef1f62c8` (299 días); verificar el plan de las demás familias antes de validar candidatas.
- **`oi_percentile_24h` / `oi_percentile_week` fuera de 0–100 (2026-11-29):** `OITrackerActor` calculaba `(oi_actual - min) / (max - min) * 100` con el máximo y el mínimo del historial, pero sin incluir el valor actual. Por eso, cuando el OI rompía el rango, el resultado salía de escala; en septiembre de 2026 se observó de −9,5 a 115. El arreglo que mantiene estos percentiles en 0–100 se incorporó después en el commit `11d3ef73`, antes del rebuild #325.

## Tier 3 — DEUDA TÉCNICA (no usar)

**Deuda remanente de Módulo 3.2:** `lthttf_*` y validación live empírica. `refreshing_*` tiene actor raw y API privada de observación, sin ejecución live ni promoción. El feed raw L2 existente no implementa esos detectores por sí solo. No confundir `lthttf_*` con las 12 claves explícitas LTHT/STHT/channeling ya portadas.

Los cuatro actores bucketed y Layering/Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement ya están registrados para fresh Replay SCREENING; en paper `interval`/`on_change` los doce (incluido Refreshing) corren detrás de `--allow-screening-depth-live` desde el libro público, con estado de gaps/feed visible y sin promoción. No se ofrecen como promoción ni como paridad live comprobada. Legacy live conserva sus detectores; su antiguo modo de backtest `full` está retirado y NO es una alternativa de ejecución.

Estos detectores solo funcionaban en el motor Legacy (modo `full`), que está RETIRADO (ver `docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md`). El arnés `scripts/audit_indicator_coverage.py` ya no mide cobertura: es un stub de rechazo (JSON + exit 2). Para cobertura actual usá el runner Nautilus (`scripts/run_backtest_nautilus.py`, que emite `metrics["indicator_coverage"]`) y leé `docs/DEPTH_AND_SUPERVISOR.md`.

---

## Cobertura empírica (estado post-retiro del motor Legacy)

El arnés `scripts/audit_indicator_coverage.py` fue RETIRADO junto con el motor Legacy (`docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md`): hoy es un stub de rechazo visible (JSON en stderr, exit 2) y ya no regenera nada.

- `backend/backtest/indicator_coverage.json` y `indicator_coverage_effective.json` quedan como **artefactos congelados**: ya no se regeneran y no tienen lector en runtime (`cache_routes` cuenta archivos de cache por nombre solamente).
- La evidencia de cobertura actual sale del runner Nautilus: `scripts/run_backtest_nautilus.py` emite `metrics["indicator_coverage"]` en cada replay.

---

## Si una estrategia te aborta — ¿qué hace el sistema?

Cuando corrés un backtest con un YAML que referencia algo no computable, ves:

```
BacktestInvalidStrategyError: La estrategia referencia indicadores no computables
en modo precise (trade-aware (precise/full llaman process_trade() tick por tick)):
  - orderflow.liq_signal_5m
Quitá esas condiciones de la estrategia o usá un modo compatible.
```

Eso es la **prueba de que el sistema dejó de mentirte**. No vas a tener "0 trades silenciosos" nunca más. Si pasa el gate, va a operar real.

---

## Matriz de port-status Nautilus — Módulos 3.0 / 3.1 / 3.3

> Consolidado desde el antiguo `ORDERFLOW_COVERAGE_MATRIX.md` (2026-06-30). Fuente de verdad de la
> cobertura por-familia de los Módulos 3.0 General, 3.1 OrderFlow y 3.3 Technical en el motor Nautilus
> canónico. La cobertura del Módulo 3.2 Depth (DOM/WALLS/STACKING/EXHAUSTION, SCREENING-only + resto
> como deuda) está documentada en las secciones de arriba de este mismo archivo.

### Módulo 3.0 — General

| Key Pattern | Actor (Nautilus) | Status | Value Type | Absent Data | Notes |
|---|---|---|---|---|---|
| `vwap_session*`, `vwap_*_tap`, `price_vs_vwap_*` | VWAPActor | ✅ ported | float | None (warmup) | Session VWAP, tap levels, price vs VWAP |
| `vwap_weekly*`, `vwap_monthly*`, `vwap_semiannual*`, `vwap_annual*` | VwapMultiperiodActor | ✅ ported | float | None (warmup) | Multi-period VWAP anchors |
| `vwap_{tf}` | VWAPActor | ✅ ported | float | None (warmup) | TF-specific VWAP |
| `ohlcv_close`, `ohlcv_{tf}_open/high/low/close` | OHLCVActor | ✅ ported | float | None (warmup) | OHLCV bars |
| `bar_stats_{tf}_*`, `bar_stats_4h_history` | BarStatsActor | ✅ ported | float | None (warmup) | Bar statistics |
| `volume_{tf}*`, `trades_{tf}*` | GeneralAccumulatorsActor | ✅ ported | float | None (warmup) | Volume and trade count accumulators |
| `oi_current`, `oi_trend_*`, `oi_change_*`, `oi_percentile_*`, `oi_divergence`, `oi_flush` | OITrackerActor | ✅ ported | float / dict | None (absent history) | Open Interest tracking and signals |
| `vpoc_{tf}`, `vah_{tf}`, `val_{tf}`, `naked_vpoc*` | VolumeProfileActor | ✅ ported | float | None (warmup) | Volume Profile levels |
| `price_high_*`, `price_low_*`, `price_range_*`, `price_daily_*`, `price_weekly_*` | PriceLevelsActor | ✅ ported | float | None (warmup) | Price level extremes |
| `funding_*` | FundingActor | ✅ ported (PR2) | float / str | None (no mark data) | Funding rate indicators |
| `net_ls_ratio`, `net_*` | NetPositionsActor | ✅ ported (PR3) + feed wired (`net-positions-backtest-feed`) | float / dict | None (no recorded topLongShortPositionRatio parquet) | Net long/short ratios; 8-key parity with legacy. Feed wired via cursor sim-time as-of (`_drain_up_to()`, drained on every `on_trade_tick` before publish, no lookahead) — usable in the generator. Retention: same ~30-day Binance endpoint window as OI history (see note below). |

### Módulo 3.1 — Order Flow

| Key Pattern | Actor (Nautilus) | Status | Value Type | Absent Data | Notes |
|---|---|---|---|---|---|
| `cvd_*` | CVDActor | ✅ ported | float / str | None (warmup) | Cumulative Volume Delta |
| `delta_*` | DeltaActor | ✅ ported | float / str | None (warmup) | Delta per bar |
| `aggressive_*` | AggressiveOrderTrackerActor | ✅ ported | float / dict | None (warmup) | Aggressive order detection |
| `absorption_*` | AbsorptionActor | ✅ ported | float / dict | None (warmup) | Parity-proven, canonical. Future redesign: `canonical-orderflow-semantics-redesign` |
| `imbalance_*` | ImbalanceActor | ✅ ported | float / dict | None (warmup) | Parity-proven, canonical. Future redesign: idem |
| `trapped_*` | TrappedActor | ✅ ported | float / dict | None (warmup) | Parity-proven, canonical. Future redesign: idem |
| `sweep_*` | SweepActor | ✅ ported | float / str / dict | None (warmup) | `sweep_direction`: BUY/SELL (legacy) → UP/DOWN (canonical), normalized in `TriggerEvaluator` |
| `sweep_follow_through_{5m,15m,1h}` | SweepActor | ✅ ported (ADR-0013) | float \| None | None (no resolution yet — first sweep's K=3-bar window hasn't closed, or restart) | LAGGING descriptor: `sign·(close[T+K]−close[T])/close[T]·100`, K=3 bars fixed cross-TF, ref=bar close (not sweep tick price). Positive=continuation, negative=faded/reversed. Hold-last-resolved (no decay). Cribado-safe (bar-close-driven, causal). Not ported to Legacy (net-new, Nautilus-only) |
| `footprint_*` | FootprintActor | ✅ ported | dict | None (warmup) | DOM Footprint (bid/ask volume per level) |
| `level_rejection_*` | LevelRejectionActor | ✅ ported | float / dict | None (warmup) | Level rejection signals |
| `oi_squeeze_*`, `oi_alignment_*`, `oi_longs_*`, `oi_shorts_*` | OISignalsActor | ✅ ported | float / str | Absent (period skipped, no fabricated 0.0) | OI-derived signals. **Feed-window caveat**: `openInterestHist` sirve solo feb-13-2026+; polls faltantes se SALTAN (keys ausentes), no se fabrica 0.0 |
| `liq_*` | LiquidationActor | ✅ ported (PR1) | float / str / dict | None (sin data forceOrder grabada) | 145-key parity. Feed wired vía cursor sim-time as-of (`_drain_up_to()`, drenado en cada `on_trade_tick` antes del publish, sin lookahead) — usable en el generator |
| `vpin_*` | AggTradeOrderFlowExtrasActor | ✅ ported | float / bool / str | None (warmup) | VPIN toxicity desde aggTrades. `V=50 BTC`, `N=50`, toxicidad activa a percentil ≥ 90 |
| `poi_*` (escalares) | AggTradeOrderFlowExtrasActor | ✅ ported | int / float | None (warmup) | POI zones desde bins de $10. Los 8 escalares por TF **bridged al catálogo LLM** (change: indicator-debt); `ready` en `coverage_matrix.py`. Las LISTAS `poi_*_zones_{tf}` (int/list) NO se bridgean por diseño (sentinel `ratio=999.0` DISPLAY-ONLY) |
| `unfinished_auction_*` | AggTradeOrderFlowExtrasActor | ✅ ported | bool / float | None (warmup/empty) | Two-sided high/low bin heuristic. **Bridged al catálogo LLM** (change: indicator-debt); `ready`. `high_price`/`low_price` pueden ser `None` |

### Módulo 3.3 — Technical

| Key Pattern | Actor (Nautilus) | Status | Value Type | Absent Data | Notes |
|---|---|---|---|---|---|
| `atr_{tf}`, `rsi_{tf}`, `ema_{tf}_*`, `sma_{tf}_*`, `wma_{tf}_*`, `bb_{tf}_*`, `macd_{tf}`, `macd_signal_{tf}`, `macd_hist_{tf}`, `adx_{tf}`, `stoch_{tf}_*`, `donchian_{tf}_*`, `keltner_{tf}_*`, `dmi_*_{tf}`, `roc_{tf}` | TechnicalIndicatorsActor | ✅ ported | float / dict | None (warmup) | Net-new Nautilus: sin contraparte legacy. `adx_{tf}` (fuerza de tendencia 0-100), `macd_signal_{tf}`/`macd_hist_{tf}` bridged al catálogo LLM (change: indicator-debt) |

### Contrato: normalización de `sweep_direction`

`canonical-orderflow-coverage` PR4 (2026-06-30):
- **Valores canónicos**: `"UP"`, `"DOWN"`. **Aliases deprecados**: `"BUY"` → `"UP"`, `"SELL"` → `"DOWN"`.
- **Punto de normalización**: `TriggerEvaluator._evaluate_condition()` resuelve legacy→canónico en evaluación.
- **Warning de deprecación**: `logging.WARNING` una vez por valor legacy por indicator key.
- **Absent data**: `None` cuando no hay sweep activo (ventana de decay 30s).
- **Backward-compatible**: YAMLs con `"BUY"`/`"SELL"` siguen funcionando; el storage interno puede ser BUY/SELL, la normalización es a nivel contrato.

### Deferral: rediseño de semántica

Los indicadores `sweep_*`, `trapped_*`, `absorption_*`, `imbalance_*` están marcados **CANONICAL** con
sus definiciones parity-proven actuales. Un cambio futuro (`canonical-orderflow-semantics-redesign`)
revisará su semántica (naming, clasificación, interpretación de señal). Hasta entonces: las definiciones
actuales son la única fuente de verdad, validadas por parity tests contra legacy.

### Resumen de cobertura

| Módulo | Familias | Ported | Notas |
|---|---|---|---|
| 3.0 General | 11 | 11 | 100% |
| 3.1 OrderFlow | 14 | 14 | 100% (con caveat de feed en `liq_*`; `poi_*`/`unfinished_auction_*` escalares ahora bridged al catálogo LLM — las listas de zonas siguen sin bridgear por diseño) |
| 3.2 Depth | — | DOM/WALLS/STACKING/EXHAUSTION/LAYERING | SCREENING-only; resto sin portar (ver secciones de arriba) |
| 3.3 Technical | 1 | 1 | 100% |

---

## Referencias

- [`manual/INDICATOR_MODULES_3X.md`](../manual/INDICATOR_MODULES_3X.md) — referencia técnica indicador-por-indicador de los 3 módulos.
- [`backend/backtest/indicator_coverage.json`](../backend/backtest/indicator_coverage.json) — artefacto congelado (el arnés que lo generaba fue retirado; cobertura actual: `metrics["indicator_coverage"]` del runner Nautilus).
- [`scripts/audit_indicator_coverage.py`](../scripts/audit_indicator_coverage.py) — RETIRADO: stub de rechazo del motor Legacy (JSON + exit 2).
- [`backend/backtest/indicator_availability.py`](../backend/backtest/indicator_availability.py) — gate de disponibilidad.
- [`docs/DEPTH_AND_SUPERVISOR.md`](DEPTH_AND_SUPERVISOR.md) — depth recorders y supervisor.
