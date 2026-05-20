# Archive Report — Fase 2 Lote 2 (port-lote-2-bars-and-oi)

**Status: COMPLETE** · Archivado 2026-05-19 · Branch `migrate/nautilus`

## Resumen

Portados 3 indicadores de bar/general a NautilusTrader: **OHLCV, BarStats, OpenInterest**, más un helper compartido **OILookup** (réplica byte-exact del lookup-dict de OI del backtester viejo). Funding + NetPositions quedaron diferidos a grabación forward (ver decisión de scope).

## Componentes

| Componente | Tipo | Notas |
|---|---|---|
| `OILookup` | helper (`backend_nautilus/data/`) | {ts→oi} byte-exact con replay.py; owns 5m-snapping; default 0.0 |
| `OHLCVActor` | BaseAccumulatorActor | tick puro, standalone |
| `BarStatsActor` | BaseAccumulatorActor | update_oi() ANTES de finalizar bar (match module.py:606-610) |
| `OITrackerActor` | standalone | 5m cadence, deque prefeed 7d desde OILookup, Option A inline injection |

## Acceptance criteria — cumplidos

- ✅ OILookup byte-identical vs replay.py
- ✅ OHLCV byte-exact synthetic + < 1e-9 real-day
- ✅ OITracker < 1e-9 real-day [2026-02-13, 2026-03-10] vs OILookup-fed old calc
- ✅ BarStats byte-exact synthetic + avg_oi_change < 1e-9 (date >= 2026-02-13)
- ✅ `git diff master -- backend/` vacío
- ⚠️ Perf <5s/día no testeable via Python for-loop (ver verify-report); OITracker mide 0.44s

## Tests: 57/57 suite completa + 13/13 OI re-run independiente

## Hallazgo importante (bug latente del sistema viejo)

El backtester viejo NUNCA alimentaba OITracker en backtest → BarStats `oi_change`/`avg_oi_change` eran 0.0 constante en todos los backtests históricos. La migración a Nautilus lo destapa y arregla. Cualquier estrategia YAML que dependiera de esos campos tenía backtests comprometidos. **Acción pendiente: auditar YAMLs que usen avg_oi_change/oi_change.** (engram: discovery/old-backtest-oi-not-fed-barstats)

## Diferido a forward recording

- **Funding**: sin data histórica (Binance guarda fundingRate, backfill factible) + bug fidelity master funding.py:55 (datetime.now()).
- **NetPositions**: paridad real-day imposible (Binance retiene ratios 30d) + bug fidelity master net_positions.py:163 (time.time()).

## Carry-forward

1. Setup grabación forward para Funding + top-trader-ratio.
2. Perf real dentro del BacktestEngine (no for-loop sintético).
3. Auditar YAMLs dependientes de OI en BarStats.
4. Eventual fix de bugs fidelity en master (net_positions, funding).

## Progreso Fase 2

Portados hasta ahora: CVD, Delta, Aggressive, VolumeAnalyzer, TradeActivity, OHLCV, BarStats, OpenInterest = **8 indicadores**. Restantes de 3.0/3.1: ~13 (orderflow: level_rejection, oi_signals, absorption, imbalance, trapped, sweep, liquidations, footprint; general: price_levels, vwap, vwap_multiperiod, volume_profile; + Funding/NetPositions forward).
