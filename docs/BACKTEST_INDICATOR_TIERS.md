# Backtest Indicator Tiers — qué podés usar HOY sin meter las patas

Esta guía te dice qué indicadores son backtesteables **ahora mismo** y cuáles necesitan algo previo. La pensaste para evitar el caso "0 trades silenciosos" (estrategia que el backtester aceptaba pero no podía computar sus indicadores).

**Spoiler tranquilizador:** el sistema te protege solo. Si un YAML referencia un indicador no computable, el gate aborta con el ofensor exacto. Si usás el Generator (manual/auto/LLM), el catálogo filtrado ni siquiera te lo ofrece. **No podés operar a ciegas.** Esta guía es para que entiendas *qué* tenés disponible y *por qué*, no para que andes evitando errores a mano.

---

## La regla en una línea

> **Mayoría de 3.0 + 3.1 → usable ya en Nautilus. `liq_*` está portado, pero solo produce señales en rangos con forceOrder grabado; sin data publica `None`. Depth (3.2) → deuda técnica, no usar.**

---

## Tier 1 — Backtesteable HOY sin acción tuya (~633 indicadores)

Funciona sobre tus aggTrades históricos (2025-01-01 → 2026-04-15, ~470 días). Cero setup.

**Módulo 3.0 General — los 130 indicadores funcionan.**
- VWAP (session, 5m/15m/1h/4h/1D)
- Volume Profile trade-based (vpoc/vah/val 4h/1D/1W + `_position` + `_tap`)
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
- Absorption (active, ratio)
- Trapped (longs/shorts active)
- Footprint (vpoc/vah/val, profile counts, sub-variantes)
- Sweep detected
- Aggressive burst detected
- Naked VPOC nearest (count, distance, bars)
- OI signals (squeeze, divergence)
- Liquidations (`liq_*`) cuando hay forceOrder histórico grabado; sin data publica `None` y no dispara condiciones.
- VPIN (`vpin_*`) desde aggTrades: bucket fijo de 50 BTC, ventana 50 buckets, percentil/gate de toxicidad; durante warmup publica `None`.
- POI (`poi_*`) desde footprint trade-based: zonas por bin de $10 con volumen dominante > 2× mediana; no usa Depth/DOM.
- Unfinished Auctions (`unfinished_auction_*`) desde footprint trade-based: extremo high/low con volumen agresivo de ambos lados; no es semántica DOM.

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

### Importante — semántica antes de usar

Estos no son indicadores "simples" (como VWAP). Son **señales derivadas**: percentiles, regimes, dominancias, scores. Tres consecuencias prácticas:

- **Necesitan masa de datos** para que el percentil signifique algo. Con 3 días de liquidaciones grabadas, `liq_value_percentile` es ruido. Con 60 días, empieza a ser señal.
- **Necesitás entender la semántica.** Antes de usar `liq_cascade_active = True` en un YAML, leé en [`manual/INDICATOR_MODULES_3X.md`](../manual/INDICATOR_MODULES_3X.md) qué define una cascada (ventana, umbral, etc.). Sino estás operando una caja negra.
- **Empezá por Tier 1.** No saltes a Tier 2 hasta que tengas un baseline funcional. Primero encontrá edge con los ~633 indicadores ya disponibles; agregá `liq_*` como capa cuando una estrategia concreta lo pida.

---

## Tier 3 — DEUDA TÉCNICA (no usar) (~123 indicadores)

**Módulo 3.2 Depth completo.** `dom_*`, `pulling_*`, `stacking_*`, `walls_*`, `lthttf_*`, `spoofing_*`, `layering_*`, `flipping_*`, etc. Funciona en live (el WebSocket de profundidad alimenta `BookTracker`), pero requiere:

- Snapshots de profundidad históricos del `DepthHFRecorder` para el rango (data/btcusdt/depth_snapshots/).
- El modo `full` del backtester (depth solo se procesa ahí).

Por decisión actual de prioridades **no se está trabajando**. El catálogo filtrado en modo `precise` no los ofrece. En modo `full` los ofrece si hay data — pero entendé que la fidelidad del replay depth es limitada (1s/20 niveles vs WS continuo).

Si en el futuro querés usarlos: validá la cobertura empírica con `scripts/audit_indicator_coverage.py --mode full` y leé `docs/DEPTH_AND_SUPERVISOR.md`.

---

## Cómo regenerar la cobertura empírica

Si tocás un indicador, agregás uno, o cambiás el backtester, re-corré:

```bash
python scripts/audit_indicator_coverage.py --mode all
```

Esto regenera `backend/backtest/indicator_coverage.json` y `indicator_coverage_effective.json` con la cobertura medida empíricamente. El catálogo del Generator y el gate del backtest leen esa data — no hace falta cambiar nada más.

Tiempos aproximados (medidos):
- `fast` 90 días → ~35 s
- `precise` 14 días → ~110 min (trade-aware, lento; deuda de performance)
- `full` 3 días → ~12 min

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

## Referencias

- [`manual/INDICATOR_MODULES_3X.md`](../manual/INDICATOR_MODULES_3X.md) — referencia técnica indicador-por-indicador de los 3 módulos.
- [`backend/backtest/indicator_coverage.json`](../backend/backtest/indicator_coverage.json) — fuente de verdad empírica.
- [`scripts/audit_indicator_coverage.py`](../scripts/audit_indicator_coverage.py) — arnés repetible.
- [`backend/backtest/indicator_availability.py`](../backend/backtest/indicator_availability.py) — gate de disponibilidad.
- [`docs/DEPTH_AND_SUPERVISOR.md`](DEPTH_AND_SUPERVISOR.md) — depth recorders y supervisor.
